import unittest

from crm_lifecycle import explicit_lifecycle_intent


class ExplicitIntent(unittest.TestCase):
    def test_complete_cancellations(self):
        for text in ('Quiero cancelar mi cita', 'Hola, queremos cancelar nuestra visita, gracias.',
                     'No podremos asistir a la cita de mañana', 'Por favor, cancelo mi cita.'):
            with self.subTest(text=text):
                self.assertEqual(explicit_lifecycle_intent(text), 'CANCEL')

    def test_complete_closures(self):
        for text in ('Ya elegimos otro colegio', 'Inscribí a mi hija en otra escuela',
                     'No deseamos continuar con el proceso de admisión.'):
            with self.subTest(text=text):
                self.assertEqual(explicit_lifecycle_intent(text), 'CLOSE')

    def test_questions_negations_conditions_quotes_and_mixed_requests_are_not_orders(self):
        for text in ('¿Cómo puedo cancelar mi cita?', 'No quiero cancelar mi cita',
                     'Si elegimos otro colegio les avisamos', 'Mi esposo dice "cancelo mi cita"',
                     'Quiero cancelar mi cita y cambiarla al viernes', 'Ya elegimos otro colegio, pero cambiamos de opinión',
                     'No podré asistir a la cita, ¿puedo ir el lunes?', 'Quiero cancelar mi solicitud de empleo',
                     'No asistí a la cita', 'Ya llegué', 'Necesito revisar mi agenda'):
            with self.subTest(text=text):
                self.assertIsNone(explicit_lifecycle_intent(text))
