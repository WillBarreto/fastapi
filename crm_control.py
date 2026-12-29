"""Audited manual CRM corrections, using the application's existing states."""
import hashlib
import html
import json
from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey


# No date-based inference of attendance, and no bypass of appointment approval.
CHOICES = {
    'EN_CALIFICACION': ('En calificación', 'IDENTIFICACION_INTERES', 'OBTENER_AREA_INTERES'),
    'PROSPECTO_INFORMADO': ('Información básica entregada', 'INVITACION_VISITA', 'OBTENER_DECISION_VISITA'),
    'COSTOS_PRESENTADOS': ('Precios otorgados', 'SEGUIMIENTO', 'ESPERAR_REACTIVACION_PROSPECTO'),
    'PENDIENTE_DE_AGENDAR': ('Pendiente de revisar agenda / definir visita', 'NEGOCIACION_CITA', 'ESPERAR_REACTIVACION_PROSPECTO'),
    'VISITA_NO_ASISTIO': ('No asistió · pendiente de reprogramar', 'SEGUIMIENTO_VISITA', 'ESPERAR_REACTIVACION_PROSPECTO'),
    'VISITA_REALIZADA': ('Visita realizada · confirmada por el colegio', 'SEGUIMIENTO_VISITA', 'ESPERAR_REACTIVACION_PROSPECTO'),
    'DESCARTADO': ('Cerrado · no desea continuar', 'SEGUIMIENTO', 'ESPERAR_REACTIVACION_PROSPECTO'),
}
APPOINTMENT_KEYS = ('FECHA_CITA', 'FECHA_CITA_ISO', 'FECHA_CITA_TEXTO',
                    'HORA_CITA', 'HORA_CITA_24H', 'HORA_CITA_TEXTO',
                    'PROPUESTA_CITA_V1', 'CITA_AUTORIZACION_V1')
APPOINTMENT_MILESTONES = {'CITA_CONFIRMADA', 'CITA_SOLICITADA', 'PROPUSO_FECHA_CITA',
                        'PROPUSO_HORA_CITA', 'ACEPTO_VISITA', 'VISITA_REALIZADA', 'VISITA_NO_ASISTIO'}


class CrmConflict(ValueError):
    pass


class CrmControl:
    def __init__(self, Base, manual, PendingTask):
        self.manual, self.PendingTask = manual, PendingTask
        class Event(Base):
            __tablename__ = 'contact_crm_events'
            id = Column(Integer, primary_key=True)
            contact_id = Column(Integer, ForeignKey('contacts.id'), nullable=False, index=True)
            actor = Column(String(80), nullable=False)
            reason = Column(Text, nullable=False)
            before_json = Column(Text, nullable=False)
            after_json = Column(Text, nullable=False)
            created_at = Column(DateTime(timezone=True), nullable=False)
        self.Event = Event

    def token(self, db, contact):
        data = [contact.status, contact.notes, self.manual.cutoff(db, contact.id)]
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()

    def change(self, contact_id, actor, status, reason, expected, get_note, set_note, context):
        reason = reason.strip()
        if status not in CHOICES or not 5 <= len(reason) <= 1000:
            raise ValueError('Selecciona un estado válido y escribe un motivo de 5 a 1000 caracteres.')
        # Drain old processing before touching commercial state; keep the existing pause.
        with self.manual.generation_barrier(contact_id, exclusive=True):
            with self.manual.locked(contact_id) as db:
                contact = db.query(self.manual.Contact).filter_by(id=contact_id).with_for_update().one()
                state = db.get(self.manual.State, contact_id)
                if not state or not state.paused:
                    raise CrmConflict('Apaga la autorespuesta antes de corregir el estado CRM.')
                if self.token(db, contact) != expected:
                    raise CrmConflict('La conversación cambió. Recarga y revisa el estado antes de guardar.')
                if db.query(self.PendingTask).filter_by(contact_id=contact_id, status='PENDIENTE').first():
                    raise CrmConflict('Hay una tarea administrativa pendiente. Resuélvela antes de corregir el estado.')
                if status == 'COSTOS_PRESENTADOS':
                    latest = db.query(self.manual.Message).filter_by(contact_id=contact_id).order_by(self.manual.Message.id.desc()).first()
                    if not latest or latest.direction != 'outgoing' or 'RECIBIO_COSTOS' not in context(contact).get('hitos_comerciales', []):
                        raise CrmConflict('Se requiere precio registrado y que el último mensaje sea del colegio, sin respuesta posterior.')
                before = dict(status=contact.status, notes=contact.notes)
                milestones = context(contact).get('hitos_comerciales', [])
                # The audit preserves every old milestone and date, while the active
                # context must no longer present an old appointment as confirmed.
                milestones = [h for h in milestones if h not in APPOINTMENT_MILESTONES]
                if status in {'VISITA_REALIZADA', 'VISITA_NO_ASISTIO'}:
                    milestones.append(status)
                for key in APPOINTMENT_KEYS:
                    set_note(contact, key, '')
                label, stage, objective = CHOICES[status]
                set_note(contact, "PRECIO_CRM", "")
                contact.status = status
                for key, value in {
                    'ETAPA_CONVERSACIONAL': stage, 'OBJETIVO_PENDIENTE': objective,
                    'FLOW_STATE': 'SEGUIMIENTO_ACORDADO',
                    'ETAPA_ANTES_SEGUIMIENTO': stage, 'ESTADO_ANTES_SEGUIMIENTO': status,
                    'OBJETIVO_ANTES_SEGUIMIENTO': objective,
                    'HITOS_COMERCIALES': json.dumps(milestones, ensure_ascii=False),
                    'CRM_CORRECCION_MANUAL': json.dumps({'estado': status, 'motivo': reason, 'actor': actor}, ensure_ascii=False),
                }.items():
                    set_note(contact, key, value)
                follow = db.query(self.manual.FollowUp).filter_by(contact_id=contact_id).first()
                if follow:
                    follow.current_commercial_status = status
                    follow.current_stage = stage
                    follow.current_objective = objective
                    follow.journey_status = 'CLOSED' if status == 'DESCARTADO' else 'ACTIVE_CONVERSION'
                    follow.active_goal_status = 'CLOSED' if status == 'DESCARTADO' else 'PAUSED'
                    follow.active_goal = ''
                    follow.next_followup_at = None
                    follow.next_nurturing_at = None
                state.revision += 1  # Reject a concurrent resume snapshot.
                self.manual.event(db, state, 'CRM_CORRECTION', actor)
                db.add(self.Event(contact_id=contact_id, actor=actor, reason=reason,
                    before_json=json.dumps(before, ensure_ascii=False),
                    after_json=json.dumps(dict(status=contact.status, notes=contact.notes), ensure_ascii=False),
                    created_at=datetime.now(timezone.utc)))

    def render(self, db, contact, phone_url):
        options = ''.join('<option value="'+key+'"'+(' selected' if key == contact.status else '')+'>'+html.escape(value[0])+'</option>' for key, value in CHOICES.items())
        events = db.query(self.Event).filter_by(contact_id=contact.id).order_by(self.Event.id.desc()).limit(10).all()
        history = ''.join('<li>'+html.escape(str(e.created_at)+' UTC · '+e.actor+' · '+json.loads(e.before_json)['status']+' → '+json.loads(e.after_json)['status']+' · '+e.reason)+'</li>' for e in events)
        return ('<details style="padding:12px;background:#f3f7f4"><summary>Estado CRM y cambios registrados</summary>'
            '<p>Corregir requiere autorespuesta apagada y ninguna tarea administrativa pendiente. '
            'No envía mensajes, no activa seguimientos y conserva los antecedentes. '
            'Las citas se confirman mediante su proceso de autorización.</p>'
            '<form method="post" action="/panel/conversations/'+phone_url+'/crm">'
            '<input type="hidden" name="expected" value="'+self.token(db, contact)+'">'
            '<select name="status" required><option value="">Selecciona el estado</option>'+options+'</select>'
            '<label>Motivo / evidencia <input name="reason" required minlength="5" maxlength="1000"></label>'
            '<button type="submit">Guardar estado CRM</button></form><ul>'+history+'</ul></details>')

    def apply_inbound(self, db, contact, kind, message, message_id, set_note, context):
        """Persist the prospect's explicit decision independently of reply delivery.

        Caller holds the per-contact generation barrier and has checked pause and
        moderation. Uses the caller's transaction for state, task and audit changes.
        """
        if kind not in {'CANCEL', 'CLOSE'}:
            return None
        ctx = context(contact)
        pending_appointment = (contact.status == 'CITA_PENDIENTE_CONFIRMACION'
                               or ctx.get('etapa_conversacional') == 'ESPERANDO_CONFIRMACION_ADMIN')
        if kind == 'CANCEL' and not (pending_appointment or contact.status == 'VISITA_CONFIRMADA'):
            return None  # Do not turn attendance or an unrelated request into a cancellation.
        before = dict(status=contact.status, notes=contact.notes)
        status = 'DESCARTADO' if kind == 'CLOSE' else 'PENDIENTE_DE_AGENDAR'
        _, stage, objective = CHOICES[status]
        milestones = [h for h in ctx.get('hitos_comerciales', []) if h not in APPOINTMENT_MILESTONES]
        contact.status = status
        for key in APPOINTMENT_KEYS:
            set_note(contact, key, '')
        for key, value in {
            'ETAPA_CONVERSACIONAL': stage, 'OBJETIVO_PENDIENTE': objective,
            'FLOW_STATE': 'SEGUIMIENTO_ACORDADO',
            'ETAPA_ANTES_SEGUIMIENTO': stage, 'ESTADO_ANTES_SEGUIMIENTO': status,
            'OBJETIVO_ANTES_SEGUIMIENTO': objective,
            'HITOS_COMERCIALES': json.dumps(milestones, ensure_ascii=False),
            'ULTIMO_INBOUND_PROCESADO_ID': str(message_id),
            'CRM_CAMBIO_PROSPECTO': json.dumps({'tipo': kind, 'message_id': message_id,
                                              'motivo': message}, ensure_ascii=False),
        }.items():
            set_note(contact, key, value)
        cancelled = []
        # Tasks have no appointment/version identity yet. Any instruction prepared
        # against this contact's old context needs a new review, never silent reuse.
        for task in db.query(self.PendingTask).filter_by(contact_id=contact.id, status='PENDIENTE').all():
            task.status = 'CANCELADA'
            task.resolved_at = datetime.now(timezone.utc)
            cancelled.append(task.id)
        follow = db.query(self.manual.FollowUp).filter_by(contact_id=contact.id).first()
        if follow:
            follow.current_commercial_status = status
            follow.current_stage = stage
            follow.current_objective = objective
            follow.journey_status = 'CLOSED' if kind == 'CLOSE' else 'ACTIVE_CONVERSION'
            follow.active_goal_status = 'CLOSED' if kind == 'CLOSE' else 'PAUSED'
            follow.active_goal = ''
            follow.next_followup_at = None
            follow.next_nurturing_at = None
        # Pending buffers through this inbound may not recreate the old appointment.
        state = db.get(self.manual.State, contact.id)
        if state is None:
            state = self.manual.State(contact_id=contact.id, paused=False, revision=0,
                reconciled_through=0, paused_after=0, changed_by='PROSPECTO',
                changed_at=datetime.now(timezone.utc), summary='', memory_json='{}', error='')
            db.add(state)
        state.reconciled_through = max(state.reconciled_through, message_id)
        db.add(self.Event(contact_id=contact.id, actor='PROSPECTO', reason=message,
            before_json=json.dumps(before, ensure_ascii=False),
            after_json=json.dumps(dict(status=status, notes=contact.notes,
                source_message_id=message_id, cancelled_task_ids=cancelled), ensure_ascii=False),
            created_at=datetime.now(timezone.utc)))
        db.commit()
        return {'status': 'crm_lifecycle_updated', 'kind': kind, 'contact_id': contact.id,
                'cancelled_task_ids': cancelled, 'message_id': message_id}
