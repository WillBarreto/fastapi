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
    def proposal(self, date='2090-06-12', time='10:30'):
        m=self.m
        self.db.refresh(self.contact)
        token=m.crm_control.token(self.db,self.contact)
        self.db.rollback()
        m.propose_appointment_from_panel(self.contact.phone_number,self.request,date,time,'Familia solicita otra fecha',token,self.db)
        self.db.expire_all()
        return self.db.query(m.AdminPendingTask).filter_by(contact_id=self.contact.id,status='PENDIENTE').one()

    def generic_task(self):
        task=self.m.AdminPendingTask(contact_id=self.contact.id,prospect_phone=self.contact.phone_number,
            status='PENDIENTE',trigger_message='Solicitud administrativa',bot_response='Revisión humana')
        self.db.add(task);self.db.commit();return task

    def test_price_stops_on_new_inbound(self):
        self.price_path('incoming')

    def test_price_stops_on_admin_review(self):
        self.price_path('admin')

    def test_price_stops_on_reclassification(self):
        self.price_path('category')

    def test_price_two_reminders_and_silent_close(self):
        self.price_path(None)

    def price_path(self, interrupt):
        from datetime import datetime, timezone, timedelta
        import admissions
        m, db, contact = self.m, self.db, self.contact
        class Clock(datetime):
            instant = datetime(2026, 12, 28, 16, 13, tzinfo=timezone.utc)
            @classmethod
            def now(cls, tz=None):
                return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)
        with patch.object(m,'datetime',Clock), patch.object(m,'FOLLOWUP_AUTOMATION_MASTER_ENABLED',True), \
             patch.object(m,'CRM_FOLLOWUP_PRE_SEND_GRACE_SECONDS',0), \
             patch.object(m,'enviar_respuesta_twilio',return_value='✅ SID: SMtest') as send:
            m.contact_operations.observe(contact,'ADMISIONES')
            row = m.ContactFollowUpState(contact_id=contact.id, prospect_phone=contact.phone_number,
                automation_enabled=True, journey_status='ACTIVE_CONVERSION', active_goal_status='ACTIVE',
                last_inbound_at=Clock.instant-timedelta(minutes=1), last_outbound_at=Clock.instant)
            db.add(row)
            decision = {'accion':'RESPONDER_COSTOS','datos_detectados':{'niveles_costos':['Primaria','Kínder']},
                        'puede_compartir_costos':True}
            gen = m.generar_respuesta_final_estructurada('Costos',{},decision,{})
            text = gen['respuesta']
            self.assertIn('$5,300',text)
            self.assertIn('$3,800',text)
            db.add(m.Message(contact_id=contact.id,direction='outgoing',content=text,timestamp=Clock.instant))
            db.commit()
            transition = m.persistir_transicion_comercial_post_envio(db,contact,
                dict(decision=decision,analisis={},generacion_respuesta=gen,respuesta_generada=text))
            m.sincronizar_crm_desde_transicion(db,contact,transition,precio_enviado=text)
            self.assertFalse(m.procesar_followup_estado_crm(db,row))
            send.assert_not_called()
            for i, due in enumerate(['2026-12-28 20:13','2026-12-29 14:42'],1):
                self.assertIsNotNone(row.next_followup_at, (transition,contact.status,contact.notes))
                Clock.instant=m.normalizar_datetime_utc(row.next_followup_at)
                self.assertEqual(Clock.instant.strftime('%Y-%m-%d %H:%M'),due)
                if interrupt and i == 2:
                    if interrupt == 'incoming':
                        m.save_message(db,contact.id,'incoming','Gracias')
                    elif interrupt == 'admin':
                        self.generic_task()
                    else:
                        m.set_note_value(contact,'CONTACT_CATEGORY','OTROS')
                        db.commit()
                    self.assertFalse(m.procesar_followup_estado_crm(db,row))
                    self.assertEqual(send.call_count,1)
                    self.assertIsNone(row.next_followup_at)
                    self.assertNotIn('SILENT',m.get_note_value(contact,'PRECIO_CRM'))
                    return
                send.return_value='✅ SID: SMstep'+str(i)
                self.assertTrue(m.procesar_followup_estado_crm(db,row))
                self.assertEqual(send.call_count,i)
            self.assertIsNone(row.next_followup_at)
            self.assertIsNone(row.next_nurturing_at)
            raw=m.get_note_value(contact,'PRECIO_CRM')
            self.assertIn('sin respuesta',admissions.panel(contact.status,'ADMISIONES',raw,row,m.LOCAL_TZ))
            self.assertFalse(m.procesar_followup_estado_crm(db,row))
            self.assertEqual(send.call_count,2)
            for level, expected in [('Primaria',True),('Secundaria',False)]:
                self.assertEqual(admissions.revisit(raw,m.cargar_configuracion_precios(),[level],
                    'Costos',{'pide_costos':True},decision),expected)

    def test_followup_chain_records_and_schedules_all_three(self):
        from datetime import datetime, timezone, timedelta
        m = self.m
        class Clock(datetime):
            instant = datetime(2026, 12, 24, 20, 11, tzinfo=timezone.utc)
            @classmethod
            def now(cls, tz=None):
                return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)
        db = self.db
        cid = self.contact.id
        with patch.object(m, 'datetime', Clock), patch.object(m, 'FOLLOWUP_AUTOMATION_MASTER_ENABLED', True), \
             patch.object(m, 'CRM_FOLLOWUP_PRE_SEND_GRACE_SECONDS', 0), \
             patch.object(m, 'generar_followup_contextual_crm', return_value='Seguimiento de prueba'), \
             patch.object(m, 'enviar_respuesta_twilio', side_effect=['✅ SID: SMtest'+str(i) for i in range(1,4)]) as send:
            row = m.ContactFollowUpState(contact_id=cid, prospect_phone=self.contact.phone_number,
                automation_enabled=True, journey_status='ACTIVE_CONVERSION', active_goal_status='ACTIVE',
                active_goal='CONDUCIR_A_CITA', current_objective='OBTENER_CONFIRMACION_INTERES',
                last_inbound_at=Clock.instant-timedelta(minutes=8), last_outbound_at=Clock.instant-timedelta(minutes=7),
                followup_step=0, next_followup_at=Clock.instant)
            db.add(row)
            db.add(m.Message(contact_id=cid, direction='outgoing', content='Pregunta', timestamp=row.last_outbound_at))
            db.commit()
            for step, due in enumerate(['2026-12-25 00:11','2026-12-25 18:33',None], 1):
                self.assertTrue(m.procesar_followup_estado_crm(db,row))
                db.refresh(row)
                self.assertEqual(send.call_count,step)
                self.assertEqual(row.followup_step,step)
                event = db.query(m.FollowUpEvent).filter_by(contact_id=cid,event_type='FOLLOWUP_SENT',step_number=step).one()
                self.assertEqual(event.twilio_sid,'SMtest'+str(step))
                self.assertEqual(db.query(m.manual_control.Origin).filter_by(message_id=event.message_id).one().origin,'SISTEMA')
                if due:
                    self.assertEqual(m.normalizar_datetime_utc(row.next_followup_at).strftime('%Y-%m-%d %H:%M'),due)
                    Clock.instant=m.normalizar_datetime_utc(row.next_followup_at)
            self.assertIsNone(row.next_followup_at)
            self.assertEqual(row.journey_status,'NURTURING')

    def test_category_independent_of_appointment_and_manual_precedence(self):
        m=self.m;self.prepare_appointment();task=self.proposal()
        before_status=self.contact.status;before_date=m.get_note_value(self.contact,'FECHA_CITA')
        token=m.crm_control.token(self.db,self.contact)
        with patch.object(m,'enviar_respuesta_twilio',side_effect=AssertionError('No send')):
            r=m.classify_contact_from_panel(self.contact.phone_number,self.request,'OTROS','Referencias laborales',token,self.db)
        self.db.refresh(self.contact);self.db.refresh(task)
        self.assertEqual(r.status_code,303);self.assertEqual(task.status,'PENDIENTE')
        self.assertEqual(self.contact.status,before_status);self.assertEqual(m.get_note_value(self.contact,'FECHA_CITA'),before_date)
        m.contact_operations.observe(self.contact,'EMPLEO')
        self.assertEqual(m.contact_operations.category(self.contact),'Otros')
        self.assertTrue(m.manual_control.snapshot(self.contact.id)['paused'])
        from panel_security import required_permission
        self.assertEqual(required_permission('/panel/conversations/x/task-close','POST'),'tasks')
        self.assertEqual(required_permission('/panel/conversations/x/category','POST'),'crm')

    def test_close_single_task_without_send_and_stale_rejection(self):
        m=self.m;task=self.generic_task();other=self.generic_task()
        token=m.contact_operations.task_token(self.db,self.contact,task)
        with patch.object(m,'enviar_respuesta_twilio',side_effect=AssertionError('No send')):
            r=m.close_task_from_panel(self.contact.phone_number,self.request,task.id,'Derivado a otro canal',token,self.db)
        self.db.refresh(task);self.db.refresh(other);self.db.refresh(self.contact)
        self.assertEqual(r.status_code,303);self.assertEqual(task.status,'CERRADA_SIN_RESPUESTA')
        self.assertEqual(other.status,'PENDIENTE');self.assertIsNone(task.final_response)
        self.assertEqual(self.contact.status,'EN_CALIFICACION')
        self.assertEqual(self.db.query(m.Message).filter_by(contact_id=self.contact.id).count(),0)
        self.assertIn('helper',task.admin_response)
        with self.assertRaises(m.HTTPException) as exc:
            m.close_task_from_panel(self.contact.phone_number,self.request,task.id,'Intento repetido',token,self.db)
        self.assertEqual(exc.exception.status_code,409)

    def test_close_rejects_changed_history_other_contact_and_appointment(self):
        m=self.m;task=self.generic_task();token=m.contact_operations.task_token(self.db,self.contact,task)
        self.db.add(m.Message(contact_id=self.contact.id,direction='incoming',content='Seguimiento nuevo'));self.db.commit()
        with self.assertRaises(m.HTTPException) as exc:
            m.close_task_from_panel(self.contact.phone_number,self.request,task.id,'Revisado antes',token,self.db)
        self.assertEqual(exc.exception.status_code,409)
        other=m.Contact(phone_number='+100'+uuid.uuid4().hex[:9],status='PROSPECTO_NUEVO',notes='')
        self.db.add(other);self.db.commit();task.contact_id=other.id;self.db.commit()
        with self.assertRaises(m.HTTPException):
            m.close_task_from_panel(self.contact.phone_number,self.request,task.id,'Otro contacto',token,self.db)
        task.contact_id=self.contact.id;task.status='RESUELTA';self.db.commit()
        self.prepare_appointment();proposal=self.proposal()
        token=m.contact_operations.task_token(self.db,self.contact,proposal)
        with self.assertRaises(m.HTTPException) as exc:
            m.close_task_from_panel(self.contact.phone_number,self.request,proposal.id,'No resolver cita',token,self.db)
        self.assertEqual(exc.exception.status_code,409)

    def test_admin_leave_pending_exits_without_repeating_menu(self):
        m=self.m;task=self.generic_task()
        m.seleccionar_tarea_admin_persistente(self.db,'whatsapp:+19999999999',task.id)
        with patch.object(m,'enviar_respuesta_twilio',return_value='ok') as send:
            result=m.procesar_respuesta_admin(self.db,'whatsapp:+19999999999','dejar pendiente')
        self.db.refresh(task);self.assertEqual(task.status,'PENDIENTE')
        self.assertEqual(result['status'],'admin_selection_cancelled')
        self.assertNotIn('Solicitud administrativa',send.call_args.args[1])
        self.assertIsNone(m.obtener_tarea_admin_seleccionada_persistente(self.db,'whatsapp:+19999999999'))

    def prepare_appointment(self):
        m=self.m;self.contact.status='VISITA_CONFIRMADA'
        for key,value in {'FECHA_CITA':'2026-11-26','HORA_CITA':'13:00','HITOS_COMERCIALES':'["CITA_CONFIRMADA"]','NOMBRE_TUTOR':'Familia de prueba'}.items():m.set_note_value(self.contact,key,value)
        self.db.commit();m.manual_control.pause(self.contact.id,'master')

    def authorize_proposal(self, task, command=None):
        from appointment_control import task_proposal
        p=task_proposal(task)
        command=command or f"AUTORIZAR {task.id} {p['date']} {p['time']}"
        return self.m.procesar_tarea_admin_seleccionada(self.db,self.contact,task,'whatsapp:+19999999999',command)

    def test_reprogramming_creates_new_pending_proposal_without_sending(self):
        m=self.m;self.prepare_appointment()
        with patch.object(m,'_enviar_respuesta_twilio_transporte',side_effect=AssertionError('send')):
            task=self.proposal()
        self.assertEqual(self.contact.status,'CITA_PENDIENTE_CONFIRMACION')
        self.assertNotIn('CITA_CONFIRMADA',m.construir_contexto_comercial_desde_contacto(self.contact)['hitos_comerciales'])
        self.assertEqual(m.get_note_value(self.contact,'NOMBRE_TUTOR'),'Familia de prueba')
        self.assertEqual(m.get_note_value(self.contact,'FECHA_CITA'),'2090-06-12')
        events=self.db.query(m.crm_control.Event).filter_by(contact_id=self.contact.id).all()
        self.assertIn('2026-11-26',events[0].before_json)
        self.assertTrue(m.manual_control.snapshot(self.contact.id)['paused'])
        self.assertEqual(self.db.query(m.Message).filter_by(contact_id=self.contact.id).count(),0)
        page=asyncio.run(m.view_full_conversation(self.contact.phone_number,self.db)).body.decode()
        self.assertIn('Autorizar y notificar',page);self.assertIn('>Rechazar</button>',page)

    def test_reprogramming_replaces_old_task_and_rejects_its_approval(self):
        m=self.m;self.prepare_appointment();old=self.proposal();new=self.proposal(time='11:30')
        self.db.refresh(old);self.assertEqual(old.status,'CANCELADA')
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ enviado') as send:
            result=self.authorize_proposal(old)
        self.assertEqual(result['status'],'admin_selected_task_not_available')
        self.assertEqual(send.call_args.args[0],'whatsapp:+19999999999')
        self.assertEqual(self.contact.status,'CITA_PENDIENTE_CONFIRMACION')
        self.assertNotEqual(old.id,new.id)

    def test_reprogramming_requires_exact_authorization_and_preserves_it_on_send_failure(self):
        m=self.m;self.prepare_appointment();task=self.proposal()
        with patch.object(m,'redactar_respuesta_admin_para_prospecto',side_effect=AssertionError('model')),patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='failed') as send:
            self.assertEqual(self.authorize_proposal(task,'ok')['status'],'appointment_authorization_rejected')
            self.assertEqual(send.call_args.args[0],'whatsapp:+19999999999')
            self.assertEqual(self.contact.status,'CITA_PENDIENTE_CONFIRMACION')
            self.assertEqual(self.authorize_proposal(task)['status'],'admin_response_send_failed')
        self.db.refresh(self.contact);self.db.refresh(task)
        self.assertEqual(self.contact.status,'VISITA_CONFIRMADA')
        self.assertEqual(task.status,'PENDIENTE')
        self.assertTrue(m.get_note_value(self.contact,'CITA_AUTORIZACION_V1'))
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ enviado'):
            self.assertEqual(self.authorize_proposal(task)['status'],'appointment_authorized')
        self.db.refresh(task);self.assertEqual(task.status,'RESUELTA')
        self.assertEqual(self.db.query(m.crm_control.Event).filter_by(contact_id=self.contact.id).count(),2)

    def test_reprogramming_can_be_rejected_without_sending_to_prospect(self):
        m=self.m;self.prepare_appointment();task=self.proposal()
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ enviado') as send:
            result=self.authorize_proposal(task,f'RECHAZAR {task.id} 2090-06-12 10:30')
        self.assertEqual(result['status'],'appointment_rejected')
        self.assertEqual(send.call_args.args[0],'whatsapp:+19999999999')
        self.db.refresh(self.contact);self.db.refresh(task)
        self.assertEqual(self.contact.status,'PENDIENTE_DE_AGENDAR')
        self.assertEqual(task.status,'RESUELTA')
        self.assertEqual(m.get_note_value(self.contact,'FECHA_CITA'),'')
        self.assertEqual(m.get_note_value(self.contact,'CITA_AUTORIZACION_V1'),'')

    def test_reprogramming_rejects_stale_form_and_cancellation_invalidates_proposal(self):
        m=self.m;self.prepare_appointment()
        token=m.crm_control.token(self.db,self.contact)
        task=self.proposal()
        with self.assertRaises(m.HTTPException) as exc:
            m.propose_appointment_from_panel(self.contact.phone_number,self.request,'2090-06-12','12:00','Otra propuesta',token,self.db)
        self.assertEqual(exc.exception.status_code,409)
        self.db.refresh(self.contact)
        inbound=m.save_message(self.db,self.contact.id,'incoming','Quiero cancelar mi cita')
        m.crm_control.apply_inbound(self.db,self.contact,'CANCEL','Quiero cancelar mi cita',inbound.id,m.set_note_value,m.construir_contexto_comercial_desde_contacto)
        self.db.refresh(task)
        self.assertEqual(task.status,'CANCELADA')
        self.assertEqual(m.get_note_value(self.contact,'PROPUESTA_CITA_V1'),'')
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ enviado'):
            self.assertEqual(self.authorize_proposal(task)['status'],'admin_selected_task_not_available')

    def test_appointment_web_buttons_check_version_contact_and_repeated_click(self):
        m=self.m;self.prepare_appointment();task=self.proposal()
        from appointment_control import task_proposal
        p=task_proposal(task)
        def click(version=p['version'],number=None):
            return m.decide_appointment_from_panel(number or self.contact.phone_number,self.request,task.id,version,'approve',self.db)
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ Mensaje enviado. SID: SM'+'b'*32) as send:
            with self.assertRaises(m.HTTPException):click(version='old')
            with self.assertRaises(m.HTTPException):click(number='+19990000000')
            send.assert_not_called()
            self.assertEqual(click().status_code,303)
            with self.assertRaises(m.HTTPException):click()
            self.assertEqual(send.call_count,1)
        self.assertTrue(m.manual_control.snapshot(self.contact.id)['paused'])
        from panel_security import required_permission
        self.assertEqual(required_permission('/panel/conversations/1/appointment-decision','POST'),'appointments')

    def test_admin_button_payload_bound_to_proposal_and_inbound_admin_only(self):
        m=self.m;self.prepare_appointment();task=self.proposal()
        from appointment_control import task_proposal
        from appointment_menu import payload
        p=task_proposal(task)
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ enviado') as send:
            result=m.whatsapp_webhook(From='whatsapp:+19999999999',Body='Autorizar',ButtonText='Autorizar',ButtonPayload=payload(p,True),NumMedia='0',MediaUrl0='',MediaContentType0='',db=self.db)
            self.assertEqual(result['status'],'appointment_authorized')
            self.assertEqual(send.call_args.args[0],'whatsapp:+19999999999')
            self.assertIn('Twilio aceptó',send.call_args.args[1])
            send.reset_mock()
            result=m.whatsapp_webhook(From='whatsapp:'+self.contact.phone_number,Body='Autorizar',ButtonText='Autorizar',ButtonPayload=payload(p,True),NumMedia='0',MediaUrl0='',MediaContentType0='',db=self.db)
            self.assertEqual(result['status'],'autoresponse_paused');send.assert_not_called()

    def test_admin_notified_on_provider_failure_and_error_visible_in_panel(self):
        m=self.m;self.prepare_appointment();task=self.proposal()
        def transport(number,text):
            return '✅ enviado' if number=='whatsapp:+19999999999' else '❌ Error Twilio: 63016'
        with patch.object(m,'_enviar_respuesta_twilio_transporte',side_effect=transport) as send:
            self.assertEqual(self.authorize_proposal(task)['status'],'admin_response_send_failed')
            self.assertEqual(send.call_args.args[0],'whatsapp:+19999999999')
            self.assertIn('no se pudo enviar',send.call_args.args[1])
        page=asyncio.run(m.view_full_conversation(self.contact.phone_number,self.db)).body.decode()
        self.assertIn('Reintentar notificación',page);self.assertIn('63016',page)
        self.assertEqual(self.contact.status,'VISITA_CONFIRMADA')

    def test_whatsapp_menu_reuses_content_and_has_web_fallback(self):
        m=self.m;self.prepare_appointment();task=self.proposal()
        import appointment_menu
        response=Mock();response.json.return_value={'sid':'HX'+'a'*32}
        with patch.dict(os.environ,{'TWILIO_API_KEY':'test','TWILIO_API_SECRET':'test','TWILIO_ACCOUNT_SID':'test','TWILIO_WHATSAPP_NUMBER':'whatsapp:+10000000000'}),patch.object(appointment_menu.requests,'post',return_value=response) as create,patch.object(m,'Client') as client:
            self.assertTrue(m.enviar_menu_propuesta_cita(self.db,self.contact,task,'whatsapp:+19999999999'))
            self.assertTrue(m.enviar_menu_propuesta_cita(self.db,self.contact,task,'whatsapp:+19999999999'))
            self.assertEqual(create.call_count,1)
            self.assertEqual(client.return_value.messages.create.call_count,2)
            buttons=create.call_args.kwargs['json']['types']['twilio/quick-reply']['actions']
            self.assertEqual([b['title'] for b in buttons],['Autorizar','Rechazar'])
        m.limpiar_seleccion_admin_persistente(db=self.db,from_number='whatsapp:+19999999999')
        tasks=m.obtener_tareas_admin_pendientes(self.db);index=next(i+1 for i,t in enumerate(tasks) if t.id==task.id)
        with patch.object(m,'enviar_menu_propuesta_cita',return_value=False),patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ enviado') as send:
            m.procesar_respuesta_admin(self.db,'whatsapp:+19999999999',str(index))
            self.assertIn('/panel/conversations/',send.call_args.args[1])

    def test_reprogramming_rejects_mutated_date_and_old_command(self):
        m=self.m;self.prepare_appointment();task=self.proposal()
        m.set_note_value(self.contact,'FECHA_CITA','2090-06-13');self.db.commit()
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ enviado') as send:
            self.assertEqual(self.authorize_proposal(task)['status'],'appointment_authorization_rejected')
        self.assertEqual(send.call_args.args[0],'whatsapp:+19999999999')
        self.assertEqual(self.contact.status,'CITA_PENDIENTE_CONFIRMACION')

    def test_reprogramming_rejects_unpaused_stale_invalid_and_unrelated_pending_task(self):
        m=self.m;self.contact.status='VISITA_CONFIRMADA';self.db.commit()
        with self.assertRaises(m.HTTPException):self.proposal()
        m.manual_control.pause(self.contact.id,'master')
        for date,time in [('2020-01-01','10:00'),('2090-02-30','10:00'),('2090-01-01','25:00')]:
            with self.assertRaises(m.HTTPException):self.proposal(date,time)
        m.crear_tarea_admin_pendiente(self.db,self.contact,'Otra consulta','Pendiente')
        with self.assertRaises(m.HTTPException):self.proposal()
        self.db.expire_all();self.assertEqual(self.contact.status,'VISITA_CONFIRMADA')
        from panel_security import required_permission
        self.assertEqual(required_permission('/panel/conversations/1/appointment','POST'),'crm')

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

    def appointment(self, pending=False):
        m=self.m
        self.contact.status='CITA_PENDIENTE_CONFIRMACION' if pending else 'VISITA_CONFIRMADA'
        for key,value in {'ETAPA_CONVERSACIONAL':'ESPERANDO_CONFIRMACION_ADMIN' if pending else 'VISITA_CONFIRMADA',
                          'OBJETIVO_PENDIENTE':'ESPERAR_CONFIRMACION_ADMIN' if pending else 'OBTENER_DATOS_CITA',
                          'FLOW_STATE':'ESPERANDO_CONFIRMACION_ADMIN' if pending else 'ESPERANDO_DATOS_CITA',
                          'HITOS_COMERCIALES':'["CITA_CONFIRMADA", "RECIBIO_COSTOS"]',
                          'FECHA_CITA':'2026-12-10','HORA_CITA':'13:00',
                          'NOMBRE_TUTOR':'Familia de prueba'}.items():m.set_note_value(self.contact,key,value)
        self.db.commit()

    def test_explicit_cancel_preempts_registration_and_preserves_audit(self):
        import json
        m=self.m;self.appointment()
        task=m.crear_tarea_admin_pendiente(self.db,self.contact,'Solicitud anterior','Pendiente')
        with patch.object(m,'procesar_datos_registro_cita',side_effect=AssertionError('registration')),             patch.object(m,'agregar_mensaje_al_buffer_whatsapp',side_effect=AssertionError('buffer')),             patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ Mensaje enviado. SID: SM'+'c'*32):
            result=self.inbound('Quiero cancelar mi cita')
        self.assertEqual(result['status'],'crm_lifecycle_updated')
        self.db.refresh(task);self.assertEqual(task.status,'CANCELADA')
        self.db.refresh(self.contact)
        self.assertEqual(self.contact.status,'PENDIENTE_DE_AGENDAR')
        self.assertEqual(m.get_note_value(self.contact,'FECHA_CITA'),'')
        self.assertEqual(m.get_note_value(self.contact,'NOMBRE_TUTOR'),'Familia de prueba')
        self.assertNotIn('CITA_CONFIRMADA',m.construir_contexto_comercial_desde_contacto(self.contact)['hitos_comerciales'])
        event=self.db.query(m.crm_control.Event).filter_by(contact_id=self.contact.id).one()
        self.assertEqual(json.loads(event.before_json)['status'],'VISITA_CONFIRMADA')
        self.assertIn('2026-12-10',json.loads(event.before_json)['notes'])
        self.assertEqual(event.actor,'PROSPECTO')
        self.assertFalse(m.manual_control.automatic_allowed(self.contact.id,result['message_id']))
        self.assertTrue(m.manual_control.automatic_allowed(self.contact.id,result['message_id']+1))

    def test_closure_invalidates_pending_approval_even_when_reply_fails(self):
        m=self.m;self.appointment(pending=True)
        task=m.crear_tarea_admin_pendiente(self.db,self.contact,'Visita el jueves','Consultaremos')
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='❌ Fallo simulado'):
            result=self.inbound('Ya elegimos otro colegio')
        self.assertFalse(result['mensaje_enviado'])
        self.db.refresh(self.contact);self.db.refresh(task)
        self.assertEqual(self.contact.status,'DESCARTADO')
        self.assertEqual(task.status,'CANCELADA')
        self.assertEqual(self.db.query(m.Message).filter_by(contact_id=self.contact.id,direction='outgoing').count(),0)
        with patch.object(m,'redactar_respuesta_admin_para_prospecto',side_effect=AssertionError('stale approval')),             patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ enviado') as sender:
            result=m.procesar_tarea_admin_seleccionada(self.db,self.contact,task,'whatsapp:+19999999999','Confirmar cita')
        self.assertEqual(result['status'],'admin_selected_task_not_available')
        self.assertEqual(sender.call_args.args[0],'whatsapp:+19999999999')
        self.assertEqual(self.contact.status,'DESCARTADO')

    def test_cancel_is_not_no_show_or_a_visit_without_an_appointment(self):
        m=self.m;self.contact.status='VISITA_REALIZADA';self.db.commit()
        with patch.object(m,'agregar_mensaje_al_buffer_whatsapp',return_value={'status':'buffered'}),             patch.object(m,'_enviar_respuesta_twilio_transporte',side_effect=AssertionError('send')),             patch.object(m,'USE_STRUCTURED_AI_FLOW',True):
            self.inbound('Quiero cancelar mi cita')
        self.db.refresh(self.contact)
        self.assertEqual(self.contact.status,'VISITA_REALIZADA')
        self.assertEqual(self.db.query(m.crm_control.Event).filter_by(contact_id=self.contact.id).count(),0)

    def test_paused_cancellation_stays_for_manual_attention(self):
        m=self.m;self.appointment();m.manual_control.pause(self.contact.id,'master')
        with patch.object(m,'_enviar_respuesta_twilio_transporte',side_effect=AssertionError('send')):
            result=self.inbound('Quiero cancelar mi cita')
        self.assertEqual(result['status'],'autoresponse_paused')
        self.db.refresh(self.contact);self.assertEqual(self.contact.status,'VISITA_CONFIRMADA')

    def test_cancellation_stops_existing_followups_without_enrolling_other_contacts(self):
        from datetime import datetime, timezone
        m=self.m;self.appointment(pending=True)
        task=m.crear_tarea_admin_pendiente(self.db,self.contact,'Visita el jueves','Consultaremos')
        row=m.ContactFollowUpState(contact_id=self.contact.id, prospect_phone=self.contact.phone_number,
            automation_enabled=True, journey_status='ACTIVE_CONVERSION', active_goal_status='ACTIVE',
            current_objective='ESPERAR_CONFIRMACION_ADMIN', last_inbound_at=datetime.now(timezone.utc),
            next_followup_at=datetime.now(timezone.utc), next_nurturing_at=datetime.now(timezone.utc))
        self.db.add(row);self.db.commit()
        other=m.Contact(phone_number='+100'+uuid.uuid4().hex[:9],status='EN_CALIFICACION',notes='',total_messages=0)
        self.db.add(other);self.db.commit()
        other_task=m.crear_tarea_admin_pendiente(self.db,other,'Otro asunto','Pendiente')
        with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='❌ Fallo simulado'):
            result=self.inbound('No podremos asistir a la cita')
        self.assertEqual(result['kind'],'CANCEL')
        self.db.refresh(row);self.db.refresh(task);self.db.refresh(other_task)
        self.assertEqual(task.status,'CANCELADA');self.assertEqual(other_task.status,'PENDIENTE')
        self.assertIsNone(row.next_followup_at);self.assertIsNone(row.next_nurturing_at)
        self.assertEqual(row.active_goal_status,'PAUSED')
        self.assertEqual(self.db.query(m.ContactFollowUpState).filter_by(contact_id=other.id).count(),0)
        with patch.object(m,'_enviar_respuesta_twilio_transporte',side_effect=AssertionError('followup')):
            self.assertFalse(m.procesar_followup_estado_crm(self.db,row))

    def test_admin_with_cached_task_rechecks_after_cancellation(self):
        m=self.m;self.appointment(pending=True)
        task=m.crear_tarea_admin_pendiente(self.db,self.contact,'Visita el jueves','Consultaremos')
        with m.SessionLocal() as stale_db:
            old_contact=stale_db.get(m.Contact,self.contact.id)
            old_task=stale_db.get(m.AdminPendingTask,task.id)
            self.assertEqual(old_task.status,'PENDIENTE')
            with patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='❌ Fallo simulado'):
                self.inbound('Quiero cancelar mi cita')
            self.assertEqual(old_task.status,'PENDIENTE')
            with patch.object(m,'redactar_respuesta_admin_para_prospecto',side_effect=AssertionError('stale approval')), patch.object(m,'_enviar_respuesta_twilio_transporte',return_value='✅ enviado') as sender:
                result=m.procesar_tarea_admin_seleccionada(stale_db,old_contact,old_task,'whatsapp:+19999999999','Confirmar cita')
            self.assertEqual(result['status'],'admin_selected_task_not_available')
            self.assertEqual(old_contact.status,'PENDIENTE_DE_AGENDAR')
            self.assertEqual(sender.call_args.args[0],'whatsapp:+19999999999')

if __name__=='__main__':unittest.main()
