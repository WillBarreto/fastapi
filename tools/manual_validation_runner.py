"""Isolated release gate. Synthetic data only; no WhatsApp or production storage."""
import json
import os
from pathlib import Path
import secrets
import signal
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

if os.getenv('MANUAL_VALIDATION_ONLY') != 'true':
    raise SystemExit('Explicit validation mode required')
if any(os.getenv(k) for k in ('TWILIO_ACCOUNT_SID','TWILIO_API_KEY','TWILIO_API_SECRET','TWILIO_WHATSAPP_NUMBER')):
    raise SystemExit('Twilio credentials must be absent')
# Refuse supplied external databases; always use a new disposable file.
if not os.getenv('DATABASE_URL','').startswith('sqlite:'):
    raise SystemExit('Only disposable SQLite allowed')
os.environ['DATABASE_URL']='sqlite:////tmp/manual-validation-'+secrets.token_hex(8)+'.db'
os.environ['FOLLOWUP_AUTOMATION_ENABLED']='false'
signal.alarm(240)
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main as m
from panel_security import verify_password

def denied(*a,**kw): raise RuntimeError('WhatsApp forbidden in validation')
m._enviar_respuesta_twilio_transporte=denied
m.enviar_respuesta_twilio=denied
m.enviar_alerta_admin_whatsapp=denied
m.enviar_template_alerta_admin_whatsapp=denied

password=secrets.token_urlsafe(24)
os.environ['WHAPSBOT_BOOTSTRAP_ADMIN_USER']='synthetic-master'
os.environ['WHAPSBOT_BOOTSTRAP_ADMIN_PASSWORD']=password
assert m.panel_security.bootstrap()
assert not m.panel_security.bootstrap()
with m.SessionLocal() as db:
    user=db.query(m.panel_security.User).one()
    assert user.is_admin and user.active and verify_password(password,user.password_hash)

cases=[('agenda',[
 ('incoming','Soy Ana, busco segundo de primaria para mi hija. Vivo en Santa Cruz Atizapán.'),
 ('outgoing','Soy el administrador del colegio. Podemos coordinar una visita cuando tengas disponibilidad.'),
 ('incoming','Gracias. Revisaré mi agenda y les escribiré después. Todavía no puedo confirmar una fecha.')], 'Ana'),
 ('precio',[
 ('incoming','Soy Carlos y busco información de primaria.'),
 ('outgoing','La colegiatura de referencia es aproximada. Los detalles se revisan durante la visita.'),
 ('incoming','Gracias, ya tengo la referencia. Por ahora no quiero programar visita.')], 'Carlos')]
results=[]
for index,(name,messages,tutor) in enumerate(cases):
    with m.SessionLocal() as db:
        contact=m.Contact(phone_number='+1000000000'+str(index),status='EN_CALIFICACION',notes='',total_messages=0)
        db.add(contact);db.commit();cid=contact.id
        m.manual_control.pause(cid,'synthetic-master')
        for direction,body in messages:
            m.save_message(db,cid,direction,body,origin='USUARIO' if direction=='incoming' else 'ADMINISTRADOR',actor='synthetic-master' if direction=='outgoing' else None)
    state=m.manual_control.resume(cid,'synthetic-master',m.extraer_memoria_historica_con_ia,m.aplicar_memoria_manual)
    with m.SessionLocal() as db:
        saved=db.get(m.manual_control.State,cid)
        memory=json.loads(saved.memory_json)['memoria']
        assert not state['paused'] and state['summary'].strip()
        assert tutor.lower() in memory.get('nombre_tutor','').lower()
        assert db.get(m.Contact,cid).status=='EN_CALIFICACION'
        assert not m.manual_control.automatic_allowed(cid,saved.reconciled_through)
        assert db.query(m.Message).filter_by(contact_id=cid).count()==len(messages)
        results.append({'case':name,'passed':True,'summary':state['summary']})
report={'passed':True,'cases':results,'bootstrap_verified':True,'whatsapp_sends':0,'production_writes':0}
print('MANUAL_LIVE_RESULT '+json.dumps(report,ensure_ascii=False),flush=True)
m.engine.dispose();signal.alarm(0)
# No public domain required. Railway's health probe succeeds only after all gates.
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body=json.dumps({'passed':True,'cases':len(results)}).encode()
        self.send_response(200 if self.path=='/validation' else 404);self.end_headers();self.wfile.write(body)
HTTPServer(('0.0.0.0',int(os.environ.get('PORT','8080'))),Handler).serve_forever()
