"""Explicit, versioned appointment proposals entered by the college."""
import html
import json
import re
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from crm_control import APPOINTMENT_KEYS, APPOINTMENT_MILESTONES, CrmConflict

PREFIX = 'WHAPSBOT_APPOINTMENT_V1:'
KEY = 'PROPUESTA_CITA_V1'
TZ = ZoneInfo('America/Mexico_City')


def appointment_time(date, time):
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date) or not re.fullmatch(r'\d{2}:\d{2}', time):
        raise ValueError('Indica fecha y hora completas.')
    result = datetime.strptime(date + ' ' + time, '%Y-%m-%d %H:%M').replace(tzinfo=TZ)
    if result <= datetime.now(TZ):
        raise ValueError('La nueva fecha y hora deben ser futuras, en horario de Ciudad de México.')
    return result


def task_proposal(task):
    raw = task.bot_response or ''
    if not raw.startswith(PREFIX):
        return None
    return json.loads(raw[len(PREFIX):])


class AppointmentControl:
    def __init__(self, crm, get_note, set_note, context):
        self.crm, self.manual = crm, crm.manual
        self.get, self.set, self.context = get_note, set_note, context

    def audit(self, db, contact, actor, reason, before):
        db.add(self.crm.Event(contact_id=contact.id, actor=actor, reason=reason,
            before_json=json.dumps(before, ensure_ascii=False),
            after_json=json.dumps(dict(status=contact.status, notes=contact.notes), ensure_ascii=False),
            created_at=datetime.now(timezone.utc)))

    def propose(self, contact_id, actor, date, time, reason, expected):
        appointment_time(date, time)
        reason = reason.strip()
        if not 5 <= len(reason) <= 1000:
            raise ValueError('Escribe un motivo de 5 a 1000 caracteres.')
        with self.manual.generation_barrier(contact_id, exclusive=True):
            with self.manual.locked(contact_id) as db:
                contact = db.query(self.manual.Contact).filter_by(id=contact_id).with_for_update().one()
                state = db.get(self.manual.State, contact_id)
                if not state or not state.paused:
                    raise CrmConflict('Apaga la autorespuesta antes de reprogramar.')
                if self.crm.token(db, contact) != expected:
                    raise CrmConflict('La conversación cambió. Recarga antes de guardar.')
                if contact.status not in {'VISITA_CONFIRMADA', 'CITA_PENDIENTE_CONFIRMACION', 'VISITA_NO_ASISTIO', 'PENDIENTE_DE_AGENDAR'}:
                    raise CrmConflict('La reprogramación requiere una visita confirmada, pendiente o no realizada.')
                before = dict(status=contact.status, notes=contact.notes)
                pending = db.query(self.crm.PendingTask).filter_by(contact_id=contact_id, status='PENDIENTE').all()
                # Do not discard a separate administrative issue.
                if any(not task_proposal(t) for t in pending):
                    raise CrmConflict('Resuelve la tarea administrativa pendiente antes de reprogramar.')
                for task in pending:
                    task.status = 'CANCELADA'
                    task.resolved_at = datetime.now(timezone.utc)
                proposal = dict(version=uuid.uuid4().hex, date=date, time=time, actor=actor)
                task = self.crm.PendingTask(contact_id=contact_id, prospect_phone=contact.phone_number,
                    status='PENDIENTE', trigger_message=f'Reprogramación: {date} a las {time} (Ciudad de México). Motivo: {reason}',
                    bot_response=PREFIX + json.dumps(proposal))
                db.add(task)
                db.flush()
                proposal['task_id'] = task.id
                task.bot_response = PREFIX + json.dumps(proposal)
                contact.status = 'CITA_PENDIENTE_CONFIRMACION'
                milestones = [h for h in self.context(contact).get('hitos_comerciales', []) if h not in APPOINTMENT_MILESTONES]
                milestones += ['CITA_SOLICITADA', 'PROPUSO_FECHA_CITA', 'PROPUSO_HORA_CITA']
                for key in APPOINTMENT_KEYS:
                    self.set(contact, key, '')
                for key, value in {
                    'FECHA_CITA': date, 'FECHA_CITA_ISO': date,
                    'HORA_CITA': time, 'HORA_CITA_24H': time,
                    KEY: json.dumps(proposal), 'CITA_AUTORIZACION_V1': '',
                    'ETAPA_CONVERSACIONAL': 'ESPERANDO_CONFIRMACION_ADMIN',
                    'OBJETIVO_PENDIENTE': 'ESPERAR_CONFIRMACION_ADMIN',
                    'FLOW_STATE': 'ESPERANDO_CONFIRMACION_ADMIN',
                    'ETAPA_ANTES_SEGUIMIENTO': 'ESPERANDO_CONFIRMACION_ADMIN',
                    'ESTADO_ANTES_SEGUIMIENTO': contact.status,
                    'OBJETIVO_ANTES_SEGUIMIENTO': 'ESPERAR_CONFIRMACION_ADMIN',
                    'HITOS_COMERCIALES': json.dumps(milestones),
                }.items():
                    self.set(contact, key, value)
                follow = db.query(self.manual.FollowUp).filter_by(contact_id=contact_id).first()
                if follow:
                    follow.current_commercial_status = contact.status
                    follow.current_stage = 'ESPERANDO_CONFIRMACION_ADMIN'
                    follow.current_objective = 'ESPERAR_CONFIRMACION_ADMIN'
                    follow.active_goal_status = 'PAUSED'
                    follow.active_goal = ''
                    follow.next_followup_at = None
                    follow.next_nurturing_at = None
                state.revision += 1
                self.manual.event(db, state, 'APPOINTMENT_PROPOSED', actor)
                self.audit(db, contact, actor, 'Reprogramación pendiente de autorización: ' + reason, before)
                return task.id

    def authorize(self, db, contact, task, actor, command):
        """Caller holds generation barrier. Exact command binds approval to proposal."""
        proposal = task_proposal(task)
        if proposal is None:
            return None
        expected = f"AUTORIZAR {task.id} {proposal['date']} {proposal['time']}"
        rejected = command.strip().upper() == f"RECHAZAR {task.id} {proposal['date']} {proposal['time']}"
        if command.strip().upper() != expected and not rejected:
            raise CrmConflict('Para autorizar responde: ' + expected + '. Para rechazar sustituye AUTORIZAR por RECHAZAR.')
        current = self.get(contact, KEY)
        if (not current or json.loads(current) != proposal or task.status != 'PENDIENTE'
                or self.get(contact, 'FECHA_CITA') != proposal['date']
                or self.get(contact, 'HORA_CITA') != proposal['time']
                or self.get(contact, 'FECHA_CITA_ISO') != proposal['date']
                or self.get(contact, 'HORA_CITA_24H') != proposal['time']
                or contact.status not in {'CITA_PENDIENTE_CONFIRMACION', 'VISITA_CONFIRMADA'}):
            raise CrmConflict('La propuesta cambió o dejó de estar pendiente. Revisa la cita actual en el panel.')
        if not rejected:
            appointment_time(proposal['date'], proposal['time'])
        before = dict(status=contact.status, notes=contact.notes)
        authorization = self.get(contact, 'CITA_AUTORIZACION_V1')
        if authorization and any(json.loads(authorization).get(k) != v for k, v in proposal.items()):
            raise CrmConflict('La autorización guardada no corresponde a esta propuesta.')
        if rejected:
            if authorization:
                raise CrmConflict('La propuesta ya fue autorizada. Para cambiarla, crea una nueva reprogramación en el panel.')
            contact.status = 'PENDIENTE_DE_AGENDAR'
            for key in APPOINTMENT_KEYS:
                self.set(contact, key, '')
            for key, value in {
                'ETAPA_CONVERSACIONAL': 'NEGOCIACION_CITA',
                'OBJETIVO_PENDIENTE': 'ESPERAR_REACTIVACION_PROSPECTO',
                'FLOW_STATE': 'SEGUIMIENTO_ACORDADO',
                'ETAPA_ANTES_SEGUIMIENTO': 'NEGOCIACION_CITA',
                'ESTADO_ANTES_SEGUIMIENTO': contact.status,
                'OBJETIVO_ANTES_SEGUIMIENTO': 'ESPERAR_REACTIVACION_PROSPECTO',
                'HITOS_COMERCIALES': json.dumps([h for h in self.context(contact).get('hitos_comerciales', []) if h not in APPOINTMENT_MILESTONES]),
            }.items():
                self.set(contact, key, value)
            task.status = 'RESUELTA'
            task.admin_response = command
            task.resolved_at = datetime.now(timezone.utc)
            self.audit(db, contact, actor, 'Propuesta de reprogramación rechazada: ' + command, before)
            db.commit()
            return {'authorized': False, 'reply': 'Propuesta rechazada. La visita queda pendiente de agendar. No se envió ningún mensaje al prospecto.'}
        if not authorization:
            contact.status = 'VISITA_CONFIRMADA'
            for key, value in {
                'CITA_AUTORIZACION_V1': json.dumps(dict(proposal, authorized_by=actor)),
                'ETAPA_CONVERSACIONAL': 'VISITA_CONFIRMADA',
                'OBJETIVO_PENDIENTE': 'OBTENER_DATOS_CITA',
                'FLOW_STATE': 'ESPERANDO_DATOS_CITA',
                'ETAPA_ANTES_SEGUIMIENTO': 'VISITA_CONFIRMADA',
                'ESTADO_ANTES_SEGUIMIENTO': 'VISITA_CONFIRMADA',
                'OBJETIVO_ANTES_SEGUIMIENTO': 'OBTENER_DATOS_CITA',
            }.items():
                self.set(contact, key, value)
            milestones = self.context(contact).get('hitos_comerciales', [])
            if 'CITA_CONFIRMADA' not in milestones:
                milestones.append('CITA_CONFIRMADA')
            self.set(contact, 'HITOS_COMERCIALES', json.dumps(milestones))
            self.audit(db, contact, actor, 'Autorización de reprogramación ' + expected, before)
            db.commit()  # Authorization remains true if notification fails.
        return {"authorized": True, "reply": f"Su visita ha sido reprogramada y autorizada para el {proposal['date']} a las {proposal['time']} (hora de Ciudad de México)."}

    def render(self, db, contact, phone_url):
        current = self.get(contact, KEY)
        info = ''
        if current:
            proposal = json.loads(current)
            task = db.get(self.crm.PendingTask, proposal['task_id'])
            if task and task.status == 'PENDIENTE':
                authorized = bool(self.get(contact, 'CITA_AUTORIZACION_V1'))
                label = 'Reintentar notificación' if authorized else 'Autorizar y notificar'
                info = ('<p>' + ('Cita autorizada; notificación pendiente.' if authorized else 'Propuesta pendiente de autorización.') + '</p>'
                    '<p><strong>' + html.escape(proposal['date'] + ' · ' + proposal['time'] + ' (Ciudad de México)') + '</strong></p>'
                    '<form method="post" action="/panel/conversations/' + phone_url + '/appointment-decision">'
                    '<input type="hidden" name="task_id" value="' + str(task.id) + '">'
                    '<input type="hidden" name="version" value="' + html.escape(proposal['version']) + '">'
                    '<button name="action" value="approve" type="submit">' + label + '</button> '
                    + ('' if authorized else '<button name="action" value="reject" type="submit">Rechazar</button>') + '</form>')
            if task and task.status == 'RESUELTA' and self.get(contact, 'CITA_AUTORIZACION_V1'):
                info += '<p>Cita autorizada.</p>'
            notification = json.loads(self.get(contact, 'CITA_ENVIO_V1') or '{}')
            if self.get(contact, 'CITA_AUTORIZACION_V1') and not notification:
                info += '<p>La autorización está registrada. No hay detalle de entrega guardado por la versión anterior.</p>'
            if notification.get('task_id') == proposal['task_id']:
                if notification.get('accepted'):
                    info += '<p>Notificación aceptada por Twilio. La entrega al destinatario aún no está confirmada.</p>'
                else:
                    info += '<p>No se pudo enviar la notificación. La autorización se conserva.'
                    if notification.get('error_code'):
                        info += ' Código del proveedor: ' + html.escape(notification['error_code']) + '.'
                    if notification.get('error_code') == '63016':
                        info += ' WhatsApp requiere un mensaje nuevo de la familia o una plantilla aprobada para reabrir la conversación.'
                    info += '</p>'
        return ('<details style="padding:12px;background:#f3f7f4"><summary>Reprogramar visita</summary>'
            '<p>Apaga la autorespuesta. La cita anterior dejará de estar confirmada y se creará una tarea '
            'para autorizar la nueva fecha y hora. Guardar no envía mensajes. Autoriza o rechaza con los botones de abajo o desde el menú administrativo de WhatsApp.</p>'
            '<form method="post" action="/panel/conversations/' + phone_url + '/appointment">'
            '<input type="hidden" name="expected" value="' + self.crm.token(db, contact) + '">'
            '<label>Nueva fecha <input type="date" name="date" required></label> '
            '<label>Hora (Ciudad de México) <input type="time" name="time" required></label> '
            '<label>Motivo <input name="reason" required minlength="5" maxlength="1000"></label> '
            '<button type="submit">Solicitar nueva autorización</button></form>' + info + '</details>')
