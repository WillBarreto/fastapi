# Atención manual y acceso individual

Este candidato añade cuentas individuales al panel y una pausa persistente de
las respuestas automáticas por contacto. Se apoya en los modelos comerciales
existentes; no cambia tarifas, políticas de información ni confirmaciones de citas.

## Acceso

El administrador inicial se crea sólo si no existe ninguna cuenta, con
`WHAPSBOT_BOOTSTRAP_ADMIN_USER` y `WHAPSBOT_BOOTSTRAP_ADMIN_PASSWORD` suministrados
por configuración privada. No publicar credenciales en este repositorio.
Después de comprobar el acceso, retirar las variables de inicialización.

El administrador puede crear cuentas, modificar permisos, deshabilitar accesos y
restablecer contraseñas. Los cambios de permisos revocan las sesiones de la cuenta.
Cada usuario puede cambiar su contraseña; esto cierra todas sus sesiones.

Permisos operativos: consulta, respuesta manual, autorespuesta y moderación.
El permiso CRM permite correcciones manuales auditadas. No cambia por sí solo la clasificación automática ni confirma citas.

Contraseñas con sal individual y PBKDF2-SHA256. Sesiones opacas revocables, con
caducidad de ocho horas y cookie Secure/HttpOnly/SameSite. Los formularios requieren
un token contra solicitudes cruzadas. El servidor comprueba las facultades,
además de ocultar formularios no autorizados. El acceso administrativo falla
cerrado si aún no se ha configurado una cuenta. Webhook y health son independientes.
La autenticidad del webhook de Twilio no se modifica en este paquete.

## Pausa y reactivación

Apagar conserva el historial entrante y permite enviar manualmente. Una revisión
persistente invalida respuestas en preparación. El envío y la aceptación de la
pausa se arbitran con bloqueos PostgreSQL; un mensaje ya aceptado por el proveedor
no se puede retirar. La pausa no equivale a bloqueo ni a cierre de tareas.

Activar espera a que termine el procesamiento anterior, analiza el historial con
el extractor existente y conserva la pausa si el análisis falla o si cambia la
conversación. La aplicación de la memoria, el corte consumido y la reactivación se
confirman juntos. No emite respuesta ni recupera seguimientos antiguos. Los datos
se conservan como memoria contextual y resumen; las sugerencias del modelo no
cambian por sí solas el estado comercial ni confirman una visita. Los mensajes de
otro número sólo pueden analizarse si fueron incorporados al historial.

Se registra el origen de mensajes nuevos en una tabla asociada. Los mensajes
anteriores conservan autor desconocido. Un mensaje manual no resuelve de forma
indiscriminada todas las tareas del contacto.

## Persistencia y validación

Tablas aditivas: contact_autoreply_state, autoreply_events, message_origins,
panel_users, panel_sessions y panel_audit_events. Crear respaldo recuperable antes
de producción. Revertir el código no debe borrar los registros de control; volver
al código antiguo también retiraría la protección de acceso y de autorespuesta.

Pruebas locales (sin envíos reales ni datos productivos):

```sh
pip install -r requirements-test.txt
python -m unittest discover -s tests -p 'test_p1*.py'
python -m unittest discover -s tests -p 'test_manual_control.py'
python -m unittest discover -s tests -p 'test_manual_integration.py'
```

Las pruebas de manual_control admiten MANUAL_TEST_DATABASE_URL sólo hacia una base
local de prueba whaps_test_manual, en 127.0.0.1:55439. Crean esquemas aislados y los
eliminan al concluir. Las pruebas de integración usan tablas sintéticas en esa
misma base aislada; nunca deben apuntarse a producción. El modelo y el transporte
externo se sustituyen por dobles durante las pruebas.

Antes de liberar: prueba de reconciliación con el modelo real en aislamiento,
verificación del acceso maestro y respaldo actualizado. Confirmar separadamente
las transiciones CRM y su interfaz antes de activar ese permiso.

## Corrección manual del estado CRM

El detalle permite corregir calificación, información básica entregada, precio
informado sin respuesta, agenda pendiente, inasistencia, visita realizada y cierre.
Requiere permiso CRM, motivo, autorespuesta apagada y ausencia de tareas
administrativas pendientes. El estado de precio requiere el hito de costos y un
último mensaje saliente. No se deduce asistencia del calendario.

Una tabla aditiva contact_crm_events conserva actor, fecha, motivo y las notas y
estado anteriores/posteriores. Se retiran fechas y confirmaciones de la cita
anterior del contexto activo; permanecen en la auditoría y los mensajes. No se
borran los datos de la familia ni se confirma una cita nueva desde este formulario.
Se sincroniza el seguimiento existente y se cancelan fechas de envío pendientes,
sin inscribir contactos históricos ni cambiar el bloqueo o la pausa de la IA.

El formulario rechaza información obsoleta si cambiaron el estado, las notas o los
mensajes. La corrección espera el procesamiento anterior y aumenta la revisión
para impedir que una reactivación concurrente aplique contexto anterior. Reactivar
sigue siendo una acción separada. Esta entrega no reclasifica el histórico ni
habilita nuevas campañas. La corrección manual no sustituye la siguiente revisión
de reglas automáticas y de repeticiones.


## P2: reglas de estado y seguimientos

Una invitación enviada conserva PROSPECTO_INFORMADO (o COSTOS_PRESENTADOS si ya
se informó precio); no registra aceptación. Las consultas explícitas de visita,
cita o recorrido no entran a la respuesta determinista de horarios escolares.
La clasificación/redacción final de esas consultas aún depende del motor existente.

Al sincronizar una transición con COSTOS_PRESENTADOS o espera explícita de
reactivación del prospecto, no se programa follow-up ni nurturing. El ejecutor
vuelve a comprobar el estado actual del contacto antes de generar un seguimiento,
incluso si había una programación antigua. No se reclasifican conversaciones
históricas ni se infiere falta de recursos por silencio. El estado de precio
manual requiere un hito registrado y último mensaje saliente; no certifica por sí
solo cuál fue el mensaje exacto que comunicó el precio.

Validación del candidato: 56 pruebas P1 y 33 de control/integración aprobadas
localmente. Las 33 se repitieron con PostgreSQL 17.12 desechable: 27 usan
PostgreSQL, las 6 de acceso siguen usando SQLite. Modelo y transporte sustituidos
por dobles; cero mensajes reales. No se ejecutó clasificación semántica con modelo
real para estos cambios.

Despliegue pendiente: revisar migración aditiva contact_crm_events, respaldo
actualizado y aceptación del paquete. Se conserva la autorización administrativa
de citas; la corrección manual no agenda ni confirma una cita nueva. Cancelar
o reabrir una cita puede registrarse como agenda pendiente con motivo, retirando
la confirmación anterior. No existe todavía agenda manual con fecha/hora en el panel.
