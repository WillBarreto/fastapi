# Reprogramación desde el panel

Con autorespuesta apagada, el permiso CRM permite proponer fecha y hora completas
(horario de Ciudad de México) y un motivo. Se admiten visitas confirmadas,
pendientes, no asistidas o pendientes de agendar. El guardado no envía mensajes.

La nueva propuesta retira la confirmación anterior, conserva tutor/alumnos e
historial auditado y crea una tarea administrativa. Una segunda propuesta
sustituye e invalida la tarea anterior. Las tareas administrativas generales
pendientes deben resolverse antes: no se descartan como si fueran citas.

En el panel se muestran **Autorizar y notificar** y **Rechazar**. El permiso
`appointments` permite resolver propuestas; se mantiene separado de `crm`.
El administrador maestro tiene acceso. Los formularios requieren sesión y CSRF,
y comprueban contacto, tarea y versión antes de actuar.

En WhatsApp administrativo, escribir `pendientes` y seleccionar la conversación.
El sistema intenta mostrar dos botones mediante Twilio Content API en la sesión
abierta por el administrador. Cada payload contiene tarea y versión. Un botón
antiguo no puede autorizar otra propuesta. Se conserva el comando completo como
compatibilidad, pero no es necesario copiarlo. Si la API de contenido no permite
crear/enviar el menú, se responde con el enlace al panel que contiene los botones.
No se envían menús a prospectos ni se crean plantillas al iniciar el servicio.

Al resolver por WhatsApp, el administrador recibe un resultado explícito. El panel
muestra autorización y aceptación/fallo de notificación por separado. La aceptación
de Twilio no es garantía de entrega final. Si se recibe 63016, se explica que hace
falta un nuevo mensaje de la familia o una plantilla aprobada; no se intenta saltar
la ventana ni enviar automáticamente una plantilla distinta.

No requiere activar autorespuesta para la respuesta administrativa. La pausa se
conserva hasta que el operador la reactive. Rechazar deja pendiente de agendar y
no envía al prospecto.

Una autorización persiste aunque falle su notificación. La tarea queda pendiente
para reintentar el envío; no se registra una segunda autorización al reintentar.
Un fallo después de entregar al proveedor y antes de registrar el resultado
conserva la limitación preexistente de entrega sin garantía de exactamente una vez.

No hay migración ni reclasificación de históricos. El alcance es reprogramación
operada desde el panel; la interpretación exhaustiva de cambios de cita escritos
libremente por WhatsApp sigue pendiente. Se usan notas versionadas y la auditoría
existente, sin tablas nuevas. Las pruebas usan contactos sintéticos y transporte
bloqueado; no prueban entregas reales de WhatsApp.
