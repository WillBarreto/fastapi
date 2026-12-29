# Admisiones del 28 de diciembre de 2026

## Cómo se aplican las reglas

- El modelo identifica la intención. El motor de negocio conserva el control de la etapa. En las etapas de presentación y método se incorpora la propuesta de valor a las instrucciones del modelo.
- Al elegir un área después del método, se utilizan los apartados RESPUESTA_BREVE de las fichas de temas. Se combinan las áreas reconocidas y se hace una pregunta para agendar visita. Si falta la ficha se conserva la invitación sin inventar detalles. Una pregunta incidental conserva el objetivo en curso.
- La tarifa autorizada está en config/precios.json. El archivo negocio/precios.txt conserva los mismos importes para el flujo anterior. Una prueba comprueba ambas fuentes.
- El seguimiento ordinario contempla siete minutos, cuatro horas tras el primer aviso y un último aviso 90 minutos antes de las 24 horas calculadas desde el mensaje entrante. Se aplica el horario de 07 a 21 h del centro de México y el ajuste nocturno del último aviso a las 20:30. Los horarios son objetivos del programador y pueden variar por el intervalo de consulta y el transporte.
- Una nueva respuesta determinista con precios y SID para admisiones elegibles omite la primera franja. Usa las franjas segunda y final. El campo followup_step indica la posición en la secuencia. Los eventos FOLLOWUP_SENT y el contador acumulado indican cuántos envíos se registraron. Un SID indica aceptación por el proveedor, sin certificar entrega ni lectura.
- La corrección de origin conserva la autoría en el mensaje. El evento de envío solo recibe sus parámetros válidos y la transacción puede programar el siguiente aviso.
- El cierre PRICE_NO_REPLY conserva COSTOS_PRESENTADOS y registra la fase SILENT en PRECIO_CRM, sin activar campañas posteriores. La evidencia incluye versión, moneda, importes y niveles. Si vuelve a solicitar informes o precios con esa referencia vigente, se invita a visita presencial. El retorno se identifica como REPEAT tras el envío. La prioridad comercial describe conducta observable.
- Ante otra tarifa, nivel nuevo identificado o consulta explícita por otro ciclo se vuelve a las reglas habituales. La detección de intención y nivel aún depende en parte del análisis del mensaje. Las citas, bajas, pausas y solicitudes de atención administrativa tienen su propio flujo.
- El cambio no crea tablas, recupera avisos vencidos ni inscribe contactos históricos. No hay que reactivar manualmente a las familias de las capturas.

## Verificación antes de publicar

Ejecutar `python tools/run_offline_tests.py`. Para validar con un número interno en un entorno aislado, comprobar la identificación de dos áreas, los importes de los tres niveles, el último mensaje entrante, la programación y las interrupciones por respuesta o atención manual. Confirmar en los registros del proveedor la entrega por separado. No probar con un prospecto real.

Una reversión del código recuperaría también las tarifas anteriores y el defecto de registro del seguimiento. En ese caso suspender la automatización y verificar las tarifas antes de reanudarla.
