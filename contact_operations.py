"""Contact purpose and audited, silent disposition of individual admin tasks."""
import hashlib
import html
import json
from datetime import datetime, timezone
from appointment_control import task_proposal
from crm_control import CrmConflict

CATEGORIES = {'ADMISIONES': 'Admisiones', 'EMPLEO': 'Empleo', 'OTROS': 'Otros'}


class ContactOperations:
    def __init__(self, crm, get_note, set_note):
        self.crm, self.manual = crm, crm.manual
        self.get_note, self.set_note = get_note, set_note

    def category(self, contact):
        return CATEGORIES.get(self.get_note(contact, 'CONTACT_CATEGORY'), 'Sin clasificar')

    def observe(self, contact, route):
        # Use the existing route decision, never keyword inference or a history sweep.
        if self.get_note(contact, 'CONTACT_CATEGORY_SOURCE') == 'MANUAL':
            return
        mapped = {'ADMISIONES': 'ADMISIONES', 'EMPLEO': 'EMPLEO',
                  'ALUMNOS_ACTUALES': 'OTROS', 'TRAMITES_ADMINISTRATIVOS': 'OTROS',
                  'PROVEEDORES': 'OTROS', 'OTRO_CONFIGURADO': 'OTROS',
                  'SIN_RUTA_CONFIGURADA': 'OTROS'}.get(route)
        if mapped:
            self.set_note(contact, 'CONTACT_CATEGORY', mapped)
            self.set_note(contact, 'CONTACT_CATEGORY_SOURCE', 'RUTA')

    def task_token(self, db, contact, task):
        values = [task.id, task.contact_id, task.status, task.trigger_message,
                  task.bot_response, self.crm.token(db, contact)]
        return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()

    def apply(self, contact_id, actor, action, expected, reason='', category='', task_id=None):
        if action not in {'category', 'close'}:
            raise ValueError('Acción inválida.')
        reason = reason.strip()
        if not 5 <= len(reason) <= 1000:
            raise ValueError('Escribe un motivo de 5 a 1000 caracteres.')
        with self.manual.generation_barrier(contact_id, exclusive=True):
            with self.manual.locked(contact_id) as db:
                contact = db.get(self.manual.Contact, contact_id)
                if contact is None:
                    raise ValueError('Contacto no encontrado.')
                before = dict(status=contact.status, notes=contact.notes)
                after_extra = {}
                if action == 'category':
                    if category not in CATEGORIES:
                        raise ValueError('Categoría inválida.')
                    if self.crm.token(db, contact) != expected:
                        raise CrmConflict('La conversación cambió. Recarga antes de clasificar.')
                    self.set_note(contact, 'CONTACT_CATEGORY', category)
                    self.set_note(contact, 'CONTACT_CATEGORY_SOURCE', 'MANUAL')
                else:
                    task = db.get(self.crm.PendingTask, task_id)
                    if not task or task.contact_id != contact_id or task.status != 'PENDIENTE':
                        raise CrmConflict('La tarea ya no está pendiente o pertenece a otro contacto.')
                    if task_proposal(task):
                        raise CrmConflict('Las propuestas de cita se autorizan o rechazan en su sección.')
                    if self.task_token(db, contact, task) != expected:
                        raise CrmConflict('La tarea o conversación cambió. Revisa antes de cerrar.')
                    before.update(task_id=task.id, task_status=task.status)
                    task.status = 'CERRADA_SIN_RESPUESTA'
                    task.admin_response = json.dumps({'action': action, 'actor': actor, 'reason': reason}, ensure_ascii=False)
                    task.final_response = None
                    task.resolved_at = datetime.now(timezone.utc)
                    after_extra = {'task_id': task.id, 'task_status': task.status}
                state = db.get(self.manual.State, contact_id)
                if state:
                    state.revision += 1
                db.add(self.crm.Event(contact_id=contact_id, actor=actor, reason=reason,
                    before_json=json.dumps(before, ensure_ascii=False),
                    after_json=json.dumps(dict(status=contact.status, notes=contact.notes, **after_extra), ensure_ascii=False),
                    created_at=datetime.now(timezone.utc)))

    def render(self, db, contact, phone_url):
        esc = html.escape
        base = '/panel/conversations/' + phone_url
        selected = self.get_note(contact, 'CONTACT_CATEGORY')
        options = ''.join('<option value="'+k+'"'+(' selected' if k == selected else '')+'>'+v+'</option>' for k,v in CATEGORIES.items())
        output = ['<details style="padding:12px"><summary>Categoría: '+esc(self.category(contact))+'</summary>',
            '<p>Clasificar no envía mensajes, no cierra tareas y no cambia citas ni autorespuesta.</p>',
            '<form method="post" action="'+base+'/category">',
            '<input type="hidden" name="expected" value="'+self.crm.token(db, contact)+'">',
            '<select name="category" required><option value="">Selecciona categoría</option>'+options+'</select>',
            '<input name="reason" placeholder="Motivo de clasificación" required minlength="5" maxlength="1000">',
            '<button type="submit">Guardar categoría</button></form></details>',
            '<details style="padding:12px"><summary>Tareas administrativas pendientes</summary>']
        tasks = db.query(self.crm.PendingTask).filter_by(contact_id=contact.id, status='PENDIENTE').order_by(self.crm.PendingTask.id).all()
        for task in tasks:
            output.append('<p>Tarea '+str(task.id)+' · Mensaje que originó la tarea: '+esc(task.trigger_message or '')+'</p>')
            if task_proposal(task):
                output.append('<p>Propuesta de cita: utiliza los botones de autorización o rechazo.</p>')
                continue
            output.extend(['<form method="post" action="'+base+'/task-close">',
                '<input type="hidden" name="task_id" value="'+str(task.id)+'">',
                '<input type="hidden" name="expected" value="'+self.task_token(db, contact, task)+'">',
                '<input name="reason" placeholder="Motivo del cierre" required minlength="5" maxlength="1000">',
                '<button type="submit">Cerrar sin responder</button></form>',
                '<p>Retira solo esta tarea. No envía mensajes ni acredita atención por otro canal.</p>'])
        if not tasks:
            output.append('<p>No hay tareas pendientes.</p>')
        output.append('<a href="/panel">Dejar pendiente y volver al panel</a></details>')
        return ''.join(output)
