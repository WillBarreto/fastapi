"""Conservative handling of explicit, standalone appointment cancellations.

Only complete statements are accepted here. Questions, conditions, quotations,
negations and mixed requests stay in the conversational flow for clarification.
"""
import re
import unicodedata


def explicit_lifecycle_intent(message):
    text = ''.join(c for c in unicodedata.normalize('NFD', message.lower())
                   if not unicodedata.combining(c))
    if any(c in text for c in '?¿"“”«»'):
        return None
    text = re.sub(r'\s+', ' ', text).strip(' .,!¡;')
    text = re.sub(r'^(?:hola|buenos dias|buenas tardes|buenas noches)[ ,.!]*', '', text)
    text = re.sub(r'^(?:por favor)[ ,.!]*', '', text)
    text = re.sub(r'[ ,.!]*(?:muchas gracias|gracias|por favor)$', '', text)
    appointment = r'(?:mi|nuestra|la) (?:cita|visita)(?: (?:de |para )?(?:hoy|manana|el lunes|el martes|el miercoles|el jueves|el viernes))?'
    cancel = (
        rf'(?:(?:quiero|queremos|necesito|necesitamos|deseo|deseamos) cancelar|cancelo|cancelamos) {appointment}',
        rf'no (?:podre|podremos|puedo|podemos) asistir a {appointment}',
    )
    close = (
        r'(?:ya )?(?:elegimos|elegi|escogimos|escogi) (?:otro colegio|otra escuela)',
        r'(?:ya )?(?:inscribi|inscribimos) a (?:mi|nuestro) (?:hijo|hija) en (?:otro colegio|otra escuela)',
        r'no (?:deseo|deseamos|quiero|queremos) continuar (?:con )?(?:el proceso de admision|el proceso de inscripcion)',
    )
    if any(re.fullmatch(pattern, text) for pattern in close):
        return 'CLOSE'
    if any(re.fullmatch(pattern, text) for pattern in cancel):
        return 'CANCEL'
    return None
