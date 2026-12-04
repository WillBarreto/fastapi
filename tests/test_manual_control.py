"""Real persistent manual control with no network or production data."""
import asyncio
import base64
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, text
from sqlalchemy.orm import declarative_base, Session
sys.path.insert(0, str(Path(__file__).parents[1]))
from manual_control import ManualControl, AutoReplySuppressed
from panel_security import PanelSecurity, hash_password, verify_password
from starlette.requests import Request
from starlette.responses import Response

class Manual(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        url=os.environ.get('MANUAL_TEST_DATABASE_URL','sqlite:///'+self.tmp.name+'/test.db')
        self.pg_admin=None
        if url.startswith('postgresql'):
            from sqlalchemy.engine import make_url
            import uuid
            target=make_url(url)
            if target.host!='127.0.0.1' or target.port!=55439 or target.database!='whaps_test_manual':
                raise ValueError('Only isolated local PostgreSQL is permitted')
            self.schema='manual_'+uuid.uuid4().hex
            self.pg_admin=create_engine(url)
            with self.pg_admin.begin() as conn:conn.execute(text('CREATE SCHEMA '+self.schema))
            self.engine=create_engine(url,connect_args={'options':'-c search_path='+self.schema+' -c statement_timeout=5000'})
        else:
            self.engine = create_engine(url, connect_args={'check_same_thread': False})
        Base = declarative_base()
        class Contact(Base):
            __tablename__ = 'contacts'
            id = Column(Integer, primary_key=True)
            phone_number = Column(String)
            notes = Column(Text, default='')
        class Message(Base):
            __tablename__ = 'messages'
            id = Column(Integer, primary_key=True)
            contact_id = Column(Integer)
            content = Column(Text)
            direction = Column(String)
        class Follow(Base):
            __tablename__ = 'contact_followup_state'
            id = Column(Integer, primary_key=True)
            contact_id = Column(Integer)
            next_followup_at = Column(DateTime)
            next_nurturing_at = Column(DateTime)
        self.c, self.m, self.f = Contact, Message, Follow
        self.control = ManualControl(Base, self.engine, Contact, Message, Follow)
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            db.add(Contact(id=1, phone_number='synthetic'))
            db.add(Message(id=1, contact_id=1, direction='incoming', content='Quedamos en revisar mi agenda.'))
            db.commit()
        self.extract = Mock(return_value={'exitoso': True, 'memoria': {'resumen_relacion': 'Revisará su agenda.'}})
        self.apply = lambda db, c, m: setattr(c, 'notes', m['resumen_relacion'])
    def tearDown(self):
        self.engine.dispose()
        if self.pg_admin:
            with self.pg_admin.begin() as conn:conn.execute(text('DROP SCHEMA '+self.schema+' CASCADE'))
            self.pg_admin.dispose()
        self.tmp.cleanup()
    def resume(self):
        return self.control.resume(1, 'admin', self.extract, self.apply)
    def test_pause_persists_and_manual_send_remains_available(self):
        self.control.pause(1, 'admin')
        self.assertTrue(self.control.snapshot(1)['paused'])
        sender = Mock(return_value='sent')
        with self.assertRaises(AutoReplySuppressed): self.control.guard_send(1, sender)
        sender.assert_not_called()
        self.assertEqual(self.control.guard_send(1, sender, manual=True), 'sent')

    def test_generations_for_same_contact_are_serialized_and_nested_calls_are_safe(self):
        from concurrent.futures import ThreadPoolExecutor
        waiting, entered = threading.Event(), threading.Event()
        def next_turn():
            waiting.set()
            with self.control.generation(1):
                entered.set()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.control.generation(1):
                with self.control.generation(1):
                    future = pool.submit(next_turn)
                    self.assertTrue(waiting.wait(2))
                    self.assertFalse(entered.wait(.1))
            future.result(timeout=5)
        self.assertTrue(entered.is_set())
    def test_resume_extracts_without_sending_and_does_not_replay_old_message(self):
        self.control.pause(1, 'admin')
        self.assertFalse(self.resume()['paused'])
        self.assertFalse(self.control.automatic_allowed(1, 1))
        self.assertTrue(self.control.automatic_allowed(1, 2))
        with Session(self.engine) as db:
            self.assertEqual(db.get(self.c, 1).notes, 'Revisará su agenda.')
            self.assertEqual(db.query(self.m).count(), 1)
    def test_pre_pause_generation_cannot_send_after_resume(self):
        sender=Mock()
        old_revision=self.control.snapshot(1)['revision']
        self.control.pause(1, 'admin'); self.resume()
        token=self.control.turn.set((1,old_revision))
        try:
            with self.control.generation(1):
                with self.assertRaises(AutoReplySuppressed):self.control.guard_send(1,sender)
        finally:self.control.turn.reset(token)
        sender.assert_not_called()
        with self.control.generation(1):self.control.guard_send(1,sender)
        sender.assert_called_once()
    def test_resume_drains_old_turn_but_allows_inbound_during_analysis(self):
        entered, release, extracted = threading.Event(), threading.Event(), threading.Event()
        errors=[]
        def old_turn():
            try:
                with self.control.generation(1):
                    entered.set();release.wait(3)
            except Exception as e:errors.append(e)
        thread=threading.Thread(target=old_turn);thread.start();self.assertTrue(entered.wait(3))
        self.control.pause(1,'admin')
        def extract(_):
            extracted.set()
            with self.control.generation(1):
                with self.control.locked(1) as db:
                    db.add(self.m(id=2,contact_id=1,direction='incoming',content='Nuevo acuerdo'))
            return {'exitoso':True,'memoria':{}}
        self.extract.side_effect=extract
        def resuming():
            try:self.resume()
            except ValueError:pass
            except Exception as e:errors.append(e)
        resume_thread=threading.Thread(target=resuming);resume_thread.start()
        self.assertFalse(extracted.wait(.1));release.set();thread.join(3);resume_thread.join(6)
        self.assertFalse(resume_thread.is_alive());self.assertTrue(extracted.is_set());self.assertFalse(errors,errors)
        self.assertTrue(self.control.snapshot(1)['paused'])
    def test_failed_extraction_stays_paused(self):
        self.control.pause(1, 'admin')
        self.extract.return_value={'exitoso': False}
        with self.assertRaises(ValueError): self.resume()
        self.assertTrue(self.control.snapshot(1)['paused'])
        self.assertTrue(self.control.snapshot(1)['error'])
    def test_new_message_during_reconciliation_invalidates_resume(self):
        self.control.pause(1, 'admin')
        def extract(_):
            with Session(self.engine) as db:
                db.add(self.m(id=2, contact_id=1, direction='incoming', content='Cambio de planes.'));db.commit()
            return {'exitoso': True, 'memoria': {'resumen_relacion': 'Obsoleto'}}
        self.extract.side_effect=extract
        with self.assertRaises(ValueError): self.resume()
        self.assertTrue(self.control.snapshot(1)['paused'])
    def test_second_pause_invalidates_reconciliation(self):
        self.control.pause(1, 'admin')
        self.extract.side_effect=lambda _: (self.control.pause(1,'admin') and {'exitoso':True,'memoria':{}})
        with self.assertRaises(ValueError): self.resume()
        self.assertTrue(self.control.snapshot(1)['paused'])
    def test_followups_cancelled_on_pause_and_resume(self):
        from datetime import datetime
        with Session(self.engine) as db:
            db.add(self.f(contact_id=1,next_followup_at=datetime.now(),next_nurturing_at=datetime.now())); db.commit()
        self.control.pause(1,'admin'); self.resume()
        with Session(self.engine) as db:
            f=db.query(self.f).first()
            self.assertIsNone(f.next_followup_at);self.assertIsNone(f.next_nurturing_at)
    def test_pause_waits_for_already_started_send_and_then_blocks_later_send(self):
        entered, release, paused = threading.Event(), threading.Event(), threading.Event()
        def sender(): entered.set(); self.assertTrue(release.wait(3)); return 'sent'
        sending=threading.Thread(target=lambda:self.control.guard_send(1,sender))
        sending.start();self.assertTrue(entered.wait(3))
        pausing=threading.Thread(target=lambda:(self.control.pause(1,'admin'),paused.set()))
        pausing.start();self.assertFalse(paused.wait(.1));release.set()
        sending.join(3);pausing.join(3);self.assertTrue(paused.is_set())
        with self.assertRaises(AutoReplySuppressed):self.control.guard_send(1,Mock())
    def test_apply_failure_rolls_back_context_and_keeps_pause(self):
        self.control.pause(1,'admin')
        def apply(db,c,m): c.notes='partial'; raise ValueError('fail')
        self.apply=apply
        with self.assertRaises(ValueError):self.resume()
        with Session(self.engine) as db:self.assertEqual(db.get(self.c,1).notes,'')
        self.assertTrue(self.control.snapshot(1)['paused'])

class Security(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI, Request, Form
        self.tmp=tempfile.TemporaryDirectory()
        self.engine=create_engine('sqlite:///'+self.tmp.name+'/auth.db',connect_args={'check_same_thread':False})
        Base=declarative_base();self.security=PanelSecurity(Base,self.engine);Base.metadata.create_all(self.engine)
        self.app=FastAPI();self.security.mount(self.app);self.app.middleware('http')(self.security.boundary)
        @self.app.get('/panel')
        def panel():return Response('<body><form method="post" action="/panel/conversations/test/send"><button>Send</button></form></body>',media_type='text/html')
        @self.app.post('/panel/conversations/test/send')
        def send(message: str=Form(...)):return {'message':message}
        @self.app.post('/panel/conversations/test/moderation')
        def moderate():return {'ok':True}
        @self.app.get('/health')
        def health():return {'ok':True}
        with Session(self.engine) as db:
            db.add(self.security.User(username='master',password_hash=hash_password('only-for-tests-123'),is_admin=True,active=True,permissions='view'))
            db.add(self.security.User(username='reader',password_hash=hash_password('only-for-tests-123'),is_admin=False,active=True,permissions='view'))
            db.commit()
    def tearDown(self):self.engine.dispose();self.tmp.cleanup()
    def run_async(self, fn):
        import httpx
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url='https://test') as client:
                await fn(client)
        asyncio.run(run())
    async def login(self,c,user='master'):
        r=await c.post('/login',data={'username':user,'password':'only-for-tests-123'})
        self.assertEqual(r.status_code,303)
        self.assertIn('HttpOnly',r.headers['set-cookie']);self.assertIn('Secure',r.headers['set-cookie'])
        return self.security.csrf(c.cookies[self.security.COOKIE])
    def test_panel_requires_login_health_does_not(self):
        async def case(c):
            self.assertEqual((await c.get('/panel')).status_code,303)
            self.assertEqual((await c.get('/health')).status_code,200)
            self.assertEqual((await c.post('/panel/conversations/test/send',data={'message':'test'})).status_code,401)
        self.run_async(case)
    def test_reader_cannot_send_or_manage_users_and_form_hidden(self):
        async def case(c):
            csrf=await self.login(c,'reader')
            r=await c.get('/panel');self.assertEqual(r.status_code,200);self.assertNotIn('>Send<',r.text)
            self.assertEqual((await c.get('/panel/users')).status_code,403)
            self.assertEqual((await c.post('/panel/conversations/test/send',data={'message':'test','csrf_token':csrf})).status_code,403)
            self.assertEqual((await c.post('/panel/conversations/test/crm',data={'status':'VISITA_REALIZADA','csrf_token':csrf})).status_code,403)
        self.run_async(case)
    def test_master_post_csrf_and_body_replay(self):
        async def case(c):
            csrf=await self.login(c)
            self.assertEqual((await c.post('/panel/conversations/test/send',data={'message':'test'})).status_code,403)
            r=await c.post('/panel/conversations/test/send',data={'message':'test','csrf_token':csrf})
            self.assertEqual(r.status_code,200);self.assertEqual(r.json()['message'],'test')
            self.assertEqual((await c.post('/panel/conversations/test/send',data={'message':'test','csrf_token':csrf},headers={'origin':'https://evil'})).status_code,403)
        self.run_async(case)
    def test_admin_can_create_and_disable_user(self):
        async def case(c):
            csrf=await self.login(c)
            r=await c.post('/panel/users',data={'username':'helper','password':'test-user-pass-123','permissions':['view','reply'],'active':'yes','csrf_token':csrf})
            self.assertEqual(r.status_code,303,r.text)
            r=await c.post('/panel/users',data={'username':'helper','permissions':['view'],'csrf_token':csrf})
            self.assertEqual(r.status_code,303,r.text)
            with Session(self.engine) as db:
                user=db.query(self.security.User).filter_by(username='helper').one()
                self.assertFalse(user.active);self.assertEqual(user.permissions,'view')
                self.assertNotIn('test-user-pass',user.password_hash)
        self.run_async(case)
    def test_own_password_rotation_revokes_sessions(self):
        async def case(c):
            csrf=await self.login(c)
            r=await c.post('/panel/account',data={'current_password':'only-for-tests-123','new_password':'changed-test-password-123','csrf_token':csrf})
            self.assertEqual(r.status_code,303,r.text)
            self.assertEqual((await c.get('/panel')).status_code,303)
        self.run_async(case)
    def test_bootstrap_never_overwrites_existing_users(self):
        with patch.dict(os.environ,{'WHAPSBOT_BOOTSTRAP_ADMIN_USER':'another','WHAPSBOT_BOOTSTRAP_ADMIN_PASSWORD':'test-password-only'}):
            self.assertFalse(self.security.bootstrap())
        with Session(self.engine) as db:self.assertEqual(db.query(self.security.User).count(),2)

if __name__=='__main__':unittest.main()
