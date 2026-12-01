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

    def test_manual_pause_does_not_unblock_contact(self):
        m=self.m;m.bloquear_contacto(self.db,self.contact,'Test','SPAM','MANUAL_PANEL')
        m.manual_control.pause(self.contact.id,'master')
        with self.assertRaises(m.HTTPException):m.update_autoresponse_from_panel(self.contact.phone_number,self.request,'resume',self.db)
        self.assertTrue(m.contacto_esta_bloqueado(self.db,self.contact.id))

if __name__=='__main__':unittest.main()
