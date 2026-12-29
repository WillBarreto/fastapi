"""Políticas de admisiones. Sin escrituras, inferencias económicas ni envíos."""
from pathlib import Path
import json
import re
import unicodedata

BASE = Path(__file__).parent / 'prompts/businesses/colegio_valle_filadelfia_santa_cruz'
TOPICS = {
    'matematico': r'matematic\w*|logica|logico|aritmetica',
    'motriz': r'fisic[oa]|motriz|motricidad|neuromotor\w*|deport\w*',
    'artistico_musical': r'artistica\w*|artistico\w*|artes?|musica\w*|violin',
    'lectura': r'lectura|leer|lectora',
    'inteligencia_emocional': r'emocional\w*|disciplina|conducta',
    'idiomas': r'idiomas?|ingles|frances',
    'pantallas_ipad': r'ipads?|pantallas?',
}
INVITE = '¿Le gustaría agendar una visita presencial para conocer cómo trabajamos en el colegio?'
GOAL = 'VISITA_TRAS_PRECIOS'
REMINDERS = {
    2: 'Si desea revisar los costos y conocer el colegio, podemos recibirle en el campus. ¿Le comparto los horarios disponibles para una visita presencial?',
    3: 'Cuando le resulte conveniente, con gusto coordinamos una visita presencial para resolver sus dudas. Puede escribirnos por este medio.',
}


def plain(text):
    return ''.join(c for c in unicodedata.normalize('NFD', text.lower())
                   if not unicodedata.combining(c))


def guidance(text, topic, invite):
    matches = [key for key, pattern in TOPICS.items()
               if re.search(r'\b(?:' + pattern + r')\b', plain(text))]
    if not matches and topic in TOPICS:
        matches.append(topic)
    parts = []
    for key in matches:
        try:
            source = (BASE / 'temas' / (key + '.txt')).read_text(encoding='utf8')
        except (OSError, UnicodeError):
            continue
        block = re.findall(r'\[RESPUESTA_BREVE\]\s*([^\n]+)\s*\[/RESPUESTA_BREVE\]', source)
        if len(block) == 1 and not re.search(r'[?$¿<>]', block[0]):
            parts.append(block[0])
    if invite:
        parts.append(INVITE)
    elif matches and not parts:
        parts.append('Permítame verificar esa información con el colegio.')
    return '\n\n'.join(parts)


def tariff(config):
    amounts = config.get('colegiaturas_mensuales') or {}
    if not amounts or not config.get('version'):
        return ''
    return json.dumps([config['version'], config.get('moneda'), amounts], sort_keys=True)


def quote(config, text):
    levels = [level for level, amount in config.get('colegiaturas_mensuales', {}).items()
              if f"{'Preescolar' if level == 'Kínder' else level}: aproximadamente ${amount:,.0f} MXN mensuales"
              in text.splitlines()]
    if levels and tariff(config):
        return json.dumps(dict(tariff=tariff(config), levels=levels, phase='ACTIVE'))
    return ''


def evidence(raw):
    try:
        data = json.loads(raw or '{}')
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def revisit(raw, config, levels, message, analysis, decision):
    info = evidence(raw)
    if (info.get('phase') not in ('SILENT', 'REPEAT') or not tariff(config)
            or info.get('tariff') != tariff(config) or set(levels) - set(info.get('levels', []))
            or decision.get('requiere_admin') or decision.get('debe_finalizar_conversacion')
            or decision.get('datos_detectados', {}).get('acepto_visita_en_turno')
            or any(analysis.get(k) for k in ('pide_cita', 'pausa_conversacion','requiere_admin',
                    'fecha_cita_texto','hora_cita_texto','cambio_fecha_cita','cierre_comercial_sin_seguimiento'))
            or decision.get('accion') not in {'RESPONDER_COSTOS','INVITAR_CITA','RESPONDER_TEMA',
                'EXPLICAR_METODO_FILADELFIA','PROFUNDIZAR_AREA_INTERES','PRESENTAR_PROPUESTA_VALOR',
                'PREGUNTAR_AREA_INTERES','CONTINUAR_INFORMES','PEDIR_REFERENCIA'}):
        return False
    text = plain(message)
    if re.search(r'\b(?:otro|otra|grado|ciclo|20\d\d|baja|privacidad|asesor|humano|cancelar|no me contacten)\b', text):
        return False
    for word, level in [('primaria','Primaria'),('secundaria','Secundaria'),('kinder','Kínder'),('preescolar','Kínder')]:
        if re.search(r'\b'+word+r'\b', text) and level not in info['levels']:
            return False
    return bool(analysis.get('pide_costos') or analysis.get('intencion_principal') in
                ('PEDIR_INFORMES','PEDIR_COSTOS') or re.search(
                    r'\b(?:informes|informacion|precios?|costos?|colegiaturas?|mensualidad|cuanto cuesta)\b', text))


def panel(status, category, raw, state, zone, event=None):
    from datetime import timezone
    from html import escape
    if status == 'COMPETENCIA':
        return '<p>Posible competencia · clasificación registrada</p>'
    if category != 'ADMISIONES':
        return ''
    profile = {
        'VISITA_CONFIRMADA':'Interés alto', 'VISITA_AGENDADA':'Interés alto',
        'CITA_PENDIENTE_CONFIRMACION':'Interés alto',
        'PENDIENTE_DE_AGENDAR':'Interés en visita · pendiente de horario',
        'PROSPECTO_INFORMADO':'Interés en admisiones',
        'COSTOS_PRESENTADOS':'Precios otorgados',
    }.get(status)
    if not profile:
        return ''
    if status == 'COSTOS_PRESENTADOS':
        profile = {'SILENT':'Informada, precios otorgados · sin respuesta',
                   'REPEAT':'Prioridad baja · consulta reiterada tras precios'}.get(evidence(raw).get('phase'), profile)

    def local(dt):
        if not dt:
            return 'sin registro'
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(zone).strftime('%d/%m/%Y %H:%M')

    details = [profile]
    if state:
        details.append('Último mensaje de la familia ' + local(state.last_inbound_at))
        details.append(f'Seguimientos acumulados {state.followup_count or 0}')
        if state.next_followup_at and state.automation_enabled:
            details.append('Próximo seguimiento ' + local(state.next_followup_at) + ' (CDMX)')
        else:
            details.append('Sin seguimiento programado')
    if event and event.event_type in ('PRICE_NO_REPLY', 'FOLLOWUP_WINDOW_OPENED', 'FOLLOWUP_CANCELLED',
                                      'FOLLOWUP_CYCLE_COMPLETED','WHATSAPP_WINDOW_EXPIRED', 'PRICE_WINDOW_OPENED'):
        details.append(event.reason or '')
    return '<p>' + escape(' · '.join(details)) + '</p>'
