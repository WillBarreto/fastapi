# Categorías y tareas administrativas

La categoría (Admisiones, Empleo u Otros) es independiente del estado comercial y la autorespuesta. El panel permite cambiarla con permiso CRM y motivo auditado. Las decisiones futuras de la ruta existente alimentan la categoría si no hay una elección manual. No se reclasifica el histórico ni se cambian automáticamente las rutas de respuesta por esta etiqueta.

El panel muestra cada tarea pendiente y el mensaje que la originó. Cerrar sin responder requiere permiso tasks, sesión, CSRF, motivo y un formulario vigente. Solo cierra esa tarea, conserva el historial y registra actor/fecha/motivo. No envía mensajes, no cambia estado/cita/pausa y no acredita resolución por correo u otro canal. Una propuesta de cita no admite este cierre: conserva autorización/rechazo. Una nueva entrada invalida el formulario anterior. Un mensaje nuevo posterior al cierre puede generar otra tarea según el flujo existente.

En WhatsApp administrativo, salir, cancelar y dejar pendiente limpian la selección sin repetir el menú ni modificar tareas. Cerrar sin responder ofrece el enlace a los botones autenticados del panel; no cierra directamente por texto. Las tareas generales usan este enlace, no botones nativos de WhatsApp. Las propuestas de cita conservan sus quick replies.

No se introduce un nuevo ENUM ni tablas. La categoría se guarda en notas y el cierre en el status VARCHAR de la tarea, con auditoría contact_crm_events. El estado comercial histórico puede seguir visible junto a la nueva categoría. No se modifica el conteo agregado histórico de prospectos en este incremento.

Validación: 114 pruebas offline, incluyendo 38 de integración; estas 38 pasan también sobre PostgreSQL 17.12 aislado. Proveedores/modelos bloqueados; ningún envío real. Cobertura de cierre individual, repetición, historial cambiado, contacto incorrecto, propuestas de cita, categoría manual y permisos de rutas.
