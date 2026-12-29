"""Casos reconstruidos del 24 y 28 de diciembre, sin datos de familias."""
import json
from types import SimpleNamespace
import unittest

import admissions as a
from offline_main import load_main


class Admissions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.n = load_main()
        cls.config = cls.n['cargar_configuracion_precios']()

    def setUp(self):
        self.contact = SimpleNamespace(id=1, status='PROSPECTO_INFORMADO',notes='CONTACT_CATEGORY:ADMISIONES')
        self.ctx = dict(zona_interes='Santa Cruz Atizapán', alumnos=[{'nivel':'Primaria'}],
            hitos_comerciales=['RECIBIO_PRESENTACION_VALOR','RECIBIO_EXPLICACION_METODO'],
            objetivo_pendiente='OBTENER_AREA_INTERES',estado_comercial=self.contact.status)

    def flow(self, msg, **analysis):
        self.n['analizar_mensaje_prospecto_con_ia'] = lambda **kw: dict({'confianza':1,'nivel':'Primaria'},**analysis)
        result = self.n['procesar_mensaje_prospecto_estructurado'](msg,self.contact,[],self.ctx)
        self.assertTrue(result['procesado'],result)
        return result

    def test_area_responds_and_advances(self):
        for msg, topic, expected in [('Artística','artistico_musical',['Suzuki']),
                ('Para el de 10 el lógico-matemático y para el de 4 fortalecimiento físico',
                 'matematico',['Knotion','equilibrio'])]:
            r = self.flow(msg,tema_interes=topic,relacion_con_objetivo_pendiente='RESPONDE_OBJETIVO')
            text = r['respuesta_generada']
            for word in expected:
                self.assertIn(word,text)
            self.assertEqual(text.count('?'),1)
            self.assertIn(a.INVITE,text)
            t = self.n['calcular_transicion_comercial_post_envio'](r,self.ctx)
            self.assertEqual(t['objetivo_pendiente'],'OBTENER_DECISION_VISITA')
            self.assertNotIn('ACEPTO_VISITA',t['hitos_comerciales'])

    def test_lateral_topic_preserves_visit(self):
        ctx = dict(self.ctx,objetivo_pendiente='OBTENER_FECHA_CITA',estado_comercial='PENDIENTE_DE_AGENDAR',
                   etapa_conversacional='NEGOCIACION_CITA')
        r = dict(analisis={'tema_interes':'idiomas'},decision={'accion':'RESPONDER_TEMA'})
        text = self.n['generar_respuesta_final_estructurada']('¿Inglés?',r['analisis'],r['decision'],{})['respuesta']
        self.assertIn('francés', text)
        self.assertNotIn(a.INVITE,text)
        self.assertEqual(self.n['calcular_transicion_comercial_post_envio'](r,ctx)['objetivo_pendiente'],'OBTENER_FECHA_CITA')

    def test_seven_sources(self):
        for topic in a.TOPICS:
            text = a.guidance('',topic,True)
            self.assertNotEqual(text,a.INVITE)
            self.assertNotIn('[RESPUESTA',text)
            self.assertEqual(text.count('?'),1)
        self.assertEqual(a.guidance('','otro',True),a.INVITE)

    def test_prices_match_both_sources(self):
        amounts = self.config['colegiaturas_mensuales']
        self.assertEqual(amounts,{'Kínder':3800,'Primaria':5300,'Secundaria':5500})
        ref = (a.BASE/'negocio/precios.txt').read_text()
        for name,value in amounts.items():
            label = 'Preescolar' if name=='Kínder' else name
            self.assertIn(f'{label}: ${value:,} MXN mensuales',ref)

    def test_no_false_price_milestone(self):
        t = self.n['calcular_transicion_comercial_post_envio'](
            dict(decision={'accion':'RESPONDER_COSTOS'},generacion_respuesta={'uso_fallback_seguro':True}),self.ctx)
        self.assertFalse(t['transicion_aplicable'])
        self.assertNotIn('RECIBIO_COSTOS',t['hitos_comerciales'])

    def test_return_invites_without_repeating(self):
        self.contact.status='COSTOS_PRESENTADOS'
        self.ctx.update(estado_comercial=self.contact.status,objetivo_pendiente='OBTENER_DECISION_VISITA',
                        etapa_conversacional='INVITACION_VISITA')
        self.ctx['hitos_comerciales']+=['RECIBIO_COSTOS','RECIBIO_RESPUESTA_PERSONALIZADA']
        info=json.dumps(dict(tariff=a.tariff(self.config),levels=['Primaria'],phase='SILENT'))
        self.n['set_note_value'](self.contact,'PRECIO_CRM',info)
        for msg, intent in [('Costos de primaria','PEDIR_COSTOS'),('Quisiera informes','PEDIR_INFORMES')]:
            r=self.flow(msg,pide_costos=intent=='PEDIR_COSTOS',intencion_principal=intent)
            self.assertEqual(r['respuesta_generada'],a.INVITE)
        for msg, extra in [('Costos secundaria',{}),('Costos otro ciclo',{}),
                           ('Costos',{'pausa_conversacion':True}),('Costos',{'pide_cita':True})]:
            self.assertFalse(a.revisit(info,self.config,[],msg,extra,{'accion':'RESPONDER_COSTOS'}))
        self.assertFalse(a.revisit(info,dict(self.config,version='nuevo'),[],'Costos',{}, {'accion':'RESPONDER_COSTOS'}))
