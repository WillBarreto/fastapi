"""Actual FastAPI module with isolated storage and provider/model boundaries blocked."""
import asyncio
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch, Mock
sys.path.insert(0,str(Path(__file__).parents[1]))

class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        url=os.environ.get('MANUAL_TEST_DATABASE_URL','sqlite:///'+cls.tmp.name+'/test.db')
        if not url.startswith('sqlite:') and url!='postgresql://agent@127.0.0.1:55439/whaps_test_manual':raise ValueError('Isolated DB required')
        cls.env=patch.dict(os.environ,{'DATABASE_URL':url,'FOLLOWUP_AUTOMATION_ENABLED':'false','GOOGLE_AI_API_KEY':'','GEMINI_API_KEY':'','ADMIN_WHATSAPP_NUMBER':'+19999999999'})
        cls.env.start()
        cls.network=patch.object(socket.socket,'connect',side_effect=AssertionError('No external network in integration test'));cls.network.start()
        import main
        cls.m=main
    @classmethod
    def tearDownClass(cls):cls.m.engine.dispose();cls.network.stop();cls.env.stop();cls.tmp.cleanup()
    def setUp(self):
        self.db=self.m.SessionLocal();self.contact=self.m.Contact(phone_number='+100'+uuid.uuid4().hex[:9],status='EN_CALIFICACION',notes='',total_messages=0)
        self.db.add(self.contact);self.db.commit()
        self.request=SimpleNamespace(state=SimpleNamespace(admin_actor='helper'))
    def tearDown(self):self.db.close()
    def inbound(self,text):
        return self.m.whatsapp_webhook(From='whatsapp:'+self.contact.phone_number,Body=text,ButtonText='',ButtonPayload='',NumMedia='0',MediaUrl0='',MediaContentType0='',db=self.db)
    def test_paused_webhook_keeps_inbound_and_does_not_call_model_or_provider(self):
        m=self.m;m.manual_control.pause(self.contact.id,'master')
        with patch.object(m,'analizar_mensaje_prospecto_con_ia',side_effect=AssertionError('model')),patch.object(m,'_enviar_respuesta_twilio_transporte',side_effect=AssertionError('send')):
            result=self.inbound('Necesito revisar mi agenda.')
        self.assertEqual(result['status'],'autoresponse_paused')
        rows=self.db.query(m.Message).filter_by(contact_id=self.contact.id).all()
        self.assertEqual(len(rows),1);self.assertEqual(rows[0].direction,'incoming')
        self.assertEqual(self.db.get(m.manual_control.Origin,rows[0].id).origin,'USUARIO')
    def test_manual_send_preserves_pending_task_and_records_author(self):
        m=self.m;m.manual_control.pause(self.contact.id,'master')
        task=m.crear_tarea_admin_pendiente(self.db,self.contact,'Solicitud','Pendiente')
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ Mensaje enviado. SID: SM'+'a'*32):
            asyncio.run(m.send_manual_message_from_panel(self.contact.phone_number,self.request,'Hola',self.db))
        self.db.refresh(task);self.assertEqual(task.status,'PENDIENTE')
        msg=self.db.query(m.Message).filter_by(contact_id=self.contact.id,direction='outgoing').one()
        origin=self.db.get(m.manual_control.Origin,msg.id);self.assertEqual(origin.origin,'ADMINISTRADOR');self.assertEqual(origin.actor,'helper')
    def test_paused_sender_cannot_bypass_gate(self):
        m=self.m;m.manual_control.pause(self.contact.id,'master')
        with patch.object(m,'_enviar_respuesta_twilio_transporte') as send:
            with self.assertRaises(m.AutoReplySuppressed):m.enviar_respuesta_twilio('whatsapp:'+self.contact.phone_number,'stale')
            send.assert_not_called()
    def test_resume_consumes_old_inbounds_without_response_or_false_visit_confirmation(self):
        m=self.m;m.save_message(self.db,self.contact.id,'incoming','Quedamos en revisar mi agenda.')
        m.manual_control.pause(self.contact.id,'master')
        result={'exitoso':True,'memoria':{'resumen_relacion':'Revisará su agenda.','estado_comercial_sugerido':'VISITA_CONFIRMADA'}}
        with patch.object(m,'_enviar_respuesta_twilio_transporte',side_effect=AssertionError('send')):
            m.manual_control.resume(self.contact.id,'master',lambda _:result,m.aplicar_memoria_manual)
        self.db.refresh(self.contact)
        self.assertEqual(self.contact.status,'EN_CALIFICACION')
        self.assertTrue(m.get_note_value(self.contact,'ULTIMO_INBOUND_PROCESADO_ID'))
        self.assertIn('Revisará',m.construir_contexto_comercial_desde_contacto(self.contact)['resumen_relacion'])
    def test_stored_html_is_not_executable_in_conversation(self):
        m=self.m;m.save_message(self.db,self.contact.id,'incoming','<script>alert(1)</script>')
        response=asyncio.run(m.view_full_conversation(self.contact.phone_number,self.db))
        self.assertIn('&lt;script&gt;',response.body.decode());self.assertNotIn('<script>alert(1)',response.body.decode())
    def test_reset_is_post_only_and_disabled_by_default(self):
        m=self.m
        route=next(r for r in m.app.routes if r.path == '/reset-contact')
        self.assertEqual(route.methods, {'POST'})
        with patch.dict(os.environ, {'ENABLE_STRUCTURED_FLOW_TEST_ENDPOINT':'false'}):
            with self.assertRaises(m.HTTPException) as exc:m.reset_contact(self.contact.phone_number,self.db)
        self.assertEqual(exc.exception.status_code,404)
    def test_reset_cleans_new_foreign_keys_only_for_allowed_test_contact(self):
        m=self.m
        m.save_message(self.db,self.contact.id,'incoming','synthetic reset')
        m.manual_control.pause(self.contact.id,'master')
        with patch.dict(os.environ,{'ENABLE_STRUCTURED_FLOW_TEST_ENDPOINT':'true','STRUCTURED_FLOW_TEST_NUMBERS':self.contact.phone_number}):
            with self.assertRaises(m.HTTPException) as exc:m.reset_contact('+10000000000',self.db)
            self.assertEqual(exc.exception.status_code,403)
            result=m.reset_contact(self.contact.phone_number,self.db)
        self.assertEqual(result['status'],'contact_deleted')
        self.assertIsNone(self.db.get(m.manual_control.State,self.contact.id))
        self.assertEqual(self.db.query(m.manual_control.Audit).filter_by(contact_id=self.contact.id).count(),0)

    def crm_change(self, status='VISITA_NO_ASISTIO', reason='El colegio confirma que no asistió', expected=None):
        m=self.m;self.db.refresh(self.contact)
        expected=expected or m.crm_control.token(self.db,self.contact)
        self.db.rollback()
        return m.update_crm_from_panel(self.contact.phone_number,self.request,status,reason,expected,self.db)

    def test_crm_no_show_removes_active_confirmation_preserves_history_and_sends_nothing(self):
        m=self.m;self.contact.status='VISITA_CONFIRMADA'
        for key,value in {'ETAPA_CONVERSACIONAL':'VISITA_CONFIRMADA','HITOS_COMERCIALES':'["CITA_CONFIRMADA", "RECIBIO_PRESENTACION_VALOR"]','FECHA_CITA':'2026-11-26','HORA_CITA':'13:00','NOMBRE_TUTOR':'Familia de prueba'}.items():m.set_note_value(self.contact,key,value)
        self.db.commit();m.manual_control.pause(self.contact.id,'master')
        with patch.object(m,'_enviar_respuesta_twilio_transporte',side_effect=AssertionError('send')),patch.object(m,'extraer_memoria_historica_con_ia',side_effect=AssertionError('model')):
            self.assertEqual(self.crm_change().status_code,303)
        self.db.refresh(self.contact);context=m.construir_contexto_comercial_desde_contacto(self.contact)
        self.assertEqual(self.contact.status,'VISITA_NO_ASISTIO')
        self.assertNotIn('CITA_CONFIRMADA',context['hitos_comerciales'])
        self.assertNotEqual(m.obtener_piso_progreso_comercial(context)['piso'],'CITA_CONFIRMADA')
        self.assertEqual(m.get_note_value(self.contact,'FECHA_CITA'),'')
        self.assertEqual(m.get_note_value(self.contact,'NOMBRE_TUTOR'),'Familia de prueba')
        event=self.db.query(m.crm_control.Event).filter_by(contact_id=self.contact.id).one()
        self.assertIn('2026-11-26',event.before_json);self.assertEqual(event.actor,'helper')
        self.assertTrue(m.manual_control.snapshot(self.contact.id)['paused'])

    def test_crm_rejects_unpaused_and_stale_form_without_writing(self):
        m=self.m
        with self.assertRaises(m.HTTPException) as exc:self.crm_change()
        self.assertEqual(exc.exception.status_code,409)
        m.manual_control.pause(self.contact.id,'master')
        token=m.crm_control.token(self.db,self.contact)
        m.save_message(self.db,self.contact.id,'incoming','Nueva información')
        with self.assertRaises(m.HTTPException) as exc:self.crm_change(expected=token)
        self.assertEqual(exc.exception.status_code,409)
        self.assertEqual(self.db.query(m.crm_control.Event).filter_by(contact_id=self.contact.id).count(),0)

    def test_crm_rejects_pending_task_and_unauthorized_confirmation(self):
        m=self.m;m.manual_control.pause(self.contact.id,'master')
        with self.assertRaises(m.HTTPException) as exc:self.crm_change(status='VISITA_CONFIRMADA')
        self.assertEqual(exc.exception.status_code,400)
        m.crear_tarea_admin_pendiente(self.db,self.contact,'Solicitud','Pendiente')
        with self.assertRaises(m.HTTPException) as exc:self.crm_change()
        self.assertEqual(exc.exception.status_code,409)

    def test_crm_preserves_no_enrollment_and_escapes_audit(self):
        m=self.m;m.manual_control.pause(self.contact.id,'master')
        self.crm_change(reason='<script>no ejecutar</script>')
        self.assertEqual(self.db.query(m.ContactFollowUpState).filter_by(contact_id=self.contact.id).count(),0)
        self.db.refresh(self.contact)
        rendered=m.crm_control.render(self.db,self.contact,'test')
        self.assertIn('&lt;script&gt;',rendered);self.assertNotIn('<script>',rendered)

    def test_crm_price_requires_evidence_and_no_reply(self):
        m=self.m;m.manual_control.pause(self.contact.id,'master')
        with self.assertRaises(m.HTTPException):self.crm_change(status='COSTOS_PRESENTADOS')
        m.agregar_hito_comercial_contacto(self.contact,'RECIBIO_COSTOS');self.db.commit()
        m.save_message(self.db,self.contact.id,'outgoing','Referencia general de colegiatura',origin='ADMINISTRADOR',actor='master')
        self.assertEqual(self.crm_change(status='COSTOS_PRESENTADOS').status_code,303)
        m.save_message(self.db,self.contact.id,'incoming','Quiero visitarles')
        with self.assertRaises(m.HTTPException) as exc:self.crm_change(status='COSTOS_PRESENTADOS')
        self.assertEqual(exc.exception.status_code,409)

    def test_crm_synchronizes_existing_followup_without_reenrolling(self):
        from datetime import datetime, timezone
        m=self.m;row=m.ContactFollowUpState(contact_id=self.contact.id,prospect_phone=self.contact.phone_number,automation_enabled=False,
            next_followup_at=datetime.now(timezone.utc),next_nurturing_at=datetime.now(timezone.utc),
            journey_status='APPOINTMENT_CONFIRMED')
        self.db.add(row);self.db.commit();m.manual_control.pause(self.contact.id,'master')
        self.crm_change();self.db.refresh(row)
        self.assertEqual(row.current_commercial_status,'VISITA_NO_ASISTIO')
        self.assertEqual(row.active_goal_status,'PAUSED')
        self.assertIsNone(row.next_followup_at);self.assertIsNone(row.next_nurturing_at)
        self.assertFalse(row.automation_enabled)

    def test_price_and_agreed_wait_do_not_schedule_followups(self):
        from datetime import datetime, timezone
        m=self.m
        row=m.ContactFollowUpState(contact_id=self.contact.id, prospect_phone=self.contact.phone_number,
            automation_enabled=True, journey_status='ACTIVE_CONVERSION',
            last_inbound_at=datetime.now(timezone.utc))
        self.db.add(row);self.db.commit()
        for status, stage, objective in [
            ('COSTOS_PRESENTADOS','INVITACION_VISITA','OBTENER_DECISION_VISITA'),
            ('PENDIENTE_DE_AGENDAR','NEGOCIACION_CITA','ESPERAR_REACTIVACION_PROSPECTO'),
        ]:
            with self.subTest(status=status):
                row.next_followup_at=datetime.now(timezone.utc)
                row.next_nurturing_at=datetime.now(timezone.utc);self.db.commit()
                m.sincronizar_crm_desde_transicion(self.db,self.contact,dict(
                    transicion_aplicada=True, estado_comercial=status,
                    etapa_conversacional=stage, objetivo_pendiente=objective))
                self.db.refresh(row)
                self.assertIsNone(row.next_followup_at)
                self.assertIsNone(row.next_nurturing_at)
                self.assertEqual(row.active_goal_status,'PAUSED')

    def test_obsolete_followup_cannot_send_after_price_or_wait(self):
        from datetime import datetime, timezone
        m=self.m
        row=m.ContactFollowUpState(contact_id=self.contact.id, prospect_phone=self.contact.phone_number,
            automation_enabled=True, journey_status='ACTIVE_CONVERSION', active_goal_status='ACTIVE',
            current_objective='OBTENER_DECISION_VISITA', last_inbound_at=datetime.now(timezone.utc))
        self.db.add(row);self.db.commit()
        for status, objective in [('COSTOS_PRESENTADOS','OBTENER_DECISION_VISITA'),
                                  ('PENDIENTE_DE_AGENDAR','ESPERAR_REACTIVACION_PROSPECTO'),
                                  ('DESCARTADO','')]:
            with self.subTest(status=status):
                self.contact.status=status
                m.set_note_value(self.contact,'OBJETIVO_PENDIENTE',objective)
                row.next_followup_at=datetime.now(timezone.utc)
                row.next_nurturing_at=datetime.now(timezone.utc);self.db.commit()
                with patch.object(m,'generar_followup_contextual_crm',side_effect=AssertionError('model')),patch.object(m,'_enviar_respuesta_twilio_transporte',side_effect=AssertionError('send')):
                    self.assertFalse(m.procesar_followup_estado_crm(self.db,row))
                self.assertIsNone(row.next_followup_at)
                self.assertIsNone(row.next_nurturing_at)

    def test_visit_timetable_is_not_school_timetable(self):
        m=self.m
        for question in ['¿En qué horario se puede realizar la visita?', 'Horarios para una cita', '¿Qué horarios tienen para el recorrido?']:
            with self.subTest(question=question):
                self.assertFalse(m.detectar_solicitud_horarios(question))
        for question in ['¿Cuál es el horario escolar?', '¿A qué hora salen?', 'Horarios de primaria']:
            self.assertTrue(m.detectar_solicitud_horarios(question))

    def test_manual_pause_does_not_unblock_contact(self):
        m=self.m;m.bloquear_contacto(self.db,self.contact,'Test','SPAM','MANUAL_PANEL')
        m.manual_control.pause(self.contact.id,'master')
        with self.assertRaises(m.HTTPException):m.update_autoresponse_from_panel(self.contact.phone_number,self.request,'resume',self.db)
        self.assertTrue(m.contacto_esta_bloqueado(self.db,self.contact.id))

if __name__=='__main__':unittest.main()
