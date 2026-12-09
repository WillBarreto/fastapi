"""Proposal-bound WhatsApp quick replies; only invoked by the admin inbound flow."""
import json
import os
import re
import requests


def payload(proposal, approve):
    return f"APPT:{'A' if approve else 'R'}:{proposal['task_id']}:{proposal['version']}"


def parse_payload(value):
    match = re.fullmatch(r'APPT:([AR]):([0-9]+):([a-f0-9]{32})', value or '', re.I)
    if not match:
        return None
    return int(match[2]), match[3].lower(), 'AUTORIZAR' if match[1].upper() == 'A' else 'RECHAZAR'


def send_menu(db, contact, proposal, to_number, get_note, set_note, client_class):
    """No prospect send. Persist content SID so a repeated menu reuses its buttons."""
    key, secret = os.getenv('TWILIO_API_KEY'), os.getenv('TWILIO_API_SECRET')
    account, sender = os.getenv('TWILIO_ACCOUNT_SID'), os.getenv('TWILIO_WHATSAPP_NUMBER')
    if not all((key, secret, account, sender)):
        return False
    try:
        cached = json.loads(get_note(contact, 'CITA_MENU_V1') or '{}')
        if cached.get('version') != proposal['version']:
            body = (f"Reprogramar visita de {contact.phone_number}\n"
                    f"Fecha: {proposal['date']}\nHora: {proposal['time']} (Ciudad de México)\n"
                    "Autorizar confirma esta propuesta e intenta notificar al prospecto. Rechazar no envía al prospecto.")
            response = requests.post('https://content.twilio.com/v1/Content', auth=(key, secret), timeout=10,
                json={'friendly_name': 'whapsbot_appointment_' + proposal['version'], 'language': 'es',
                      'types': {'twilio/quick-reply': {'body': body, 'actions': [
                          {'title': 'Autorizar', 'id': payload(proposal, True)},
                          {'title': 'Rechazar', 'id': payload(proposal, False)}]}}})
            response.raise_for_status()
            sid = response.json()['sid']
            if not re.fullmatch(r'HX[a-fA-F0-9]{32}', sid):
                return False
            cached = dict(version=proposal['version'], sid=sid)
            set_note(contact, 'CITA_MENU_V1', json.dumps(cached))
            db.commit()
        client_class(key, secret, account).messages.create(content_sid=cached['sid'], from_=sender, to=to_number)
        return True
    except Exception as exc:
        # Never log credentials, provider URLs or the full exception.
        print('APPOINTMENT_MENU_UNAVAILABLE ' + type(exc).__name__)
        return False
