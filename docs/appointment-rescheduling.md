# Reprogramación desde el panel

Con autorespuesta apagada, el permiso CRM permite proponer fecha y hora completas
(horario de Ciudad de México) y un motivo. Se admiten visitas confirmadas,
pendientes, no asistidas o pendientes de agendar. El guardado no envía mensajes.

La nueva propuesta retira la confirmación anterior, conserva tutor/alumnos e
historial auditado y crea una tarea administrativa. Una segunda propuesta
sustituye e invalida la tarea anterior. Las tareas administrativas generales
pendientes deben resolverse antes: no se descartan como si fueran citas.

En el WhatsApp administrativo, escribir `pendientes`, seleccionar la conversación
y copiar el comando que muestra el sistema:

`AUTORIZAR <id de tarea> <AAAA-MM-DD> <HH:MM>`

La autorización sólo sirve para esa tarea, versión, fecha y hora. `ok` no basta.
El sistema confirma al prospecto la fecha/hora exactas y solicita únicamente los
datos faltantes. No requiere activar autorespuesta para la respuesta administrativa.
La pausa se conserva hasta que el operador la reactive.

Para rechazar usar `RECHAZAR` con el mismo identificador, fecha y hora. La visita
queda pendiente de agendar; no se envía un mensaje automático al prospecto.

Una autorización persiste aunque falle su notificación. La tarea queda pendiente
para reintentar el envío; no se registra una segunda autorización al reintentar.
Un fallo después de entregar al proveedor y antes de registrar el resultado
conserva la limitación preexistente de entrega sin garantía de exactamente una vez.

No hay migración ni reclasificación de históricos. El alcance es reprogramación
operada desde el panel; la interpretación exhaustiva de cambios de cita escritos
libremente por WhatsApp sigue pendiente. Se usan notas versionadas y la auditoría
existente, sin tablas nuevas. Las pruebas usan contactos sintéticos y transporte
bloqueado; no prueban entregas reales de WhatsApp.
