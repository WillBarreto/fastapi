# Cancelaciones explícitas: candidato P2

Una entrada completa como «Quiero cancelar mi cita» retira la confirmación activa
y deja el contacto pendiente de agendar, sin seguimientos. «Ya elegimos otro colegio»
cierra el proceso como DESCARTADO. La corrección se guarda antes del acuse; un fallo
de WhatsApp no restaura la cita ni registra una respuesta que no se envió.

La ruta opera después de comprobar pausa y moderación, antes de solicitar datos
del tutor/alumno. Conserva el estado y las notas anteriores en contact_crm_events,
asocia la entrada fuente e invalida las tareas pendientes del mismo contacto.
Las tareas carecen aún de identidad/versionado de cita: una instrucción preparada
contra el contexto anterior requiere una revisión nueva. No afecta tareas de
otros contactos ni crea cohortes de seguimiento.

Las operaciones de un contacto se serializan en PostgreSQL. Las respuestas del
administrador vuelven a leer la tarea al adquirir ese turno; una tarea cancelada
no puede confirmar la cita. Los lotes anteriores a la cancelación quedan consumidos.

## Alcance y pendientes

La detección usa frases completas conservadoras, cubiertas por tests. Preguntas,
condiciones, negaciones, citas textuales, mensajes mixtos y solicitudes de cambiar
fecha permanecen en el flujo existente; no se da por resuelta su interpretación
semántica. Tampoco se infiere inasistencia ni asistencia. Una cancelación sólo se
aplica a una cita confirmada o pendiente de aprobación; una elección explícita de
otra escuela puede cerrar un prospecto sin cita.

Pendientes de P2: ampliación semántica contextual, reprogramación con fecha/hora y
nueva autorización, revisión de múltiples alumnos y reconciliación de acuerdos
manuales. No se reclasifica el histórico ni se acredita funcionamiento productivo
de este candidato antes de desplegarlo.

## Validación

`python tools/run_offline_tests.py` ejecuta cada módulo en un proceso separado,
con almacenamiento sintético y proveedores/modelos bloqueados. No utilizar
`unittest discover` sobre todos los módulos en un solo proceso: main conserva la
conexión de la primera base temporal, que su suite elimina al terminar.

También se ejecutan los módulos manual_control y manual_integration con
MANUAL_TEST_DATABASE_URL apuntando exclusivamente al PostgreSQL de prueba en
127.0.0.1:55439/whaps_test_manual. Incluyen serialización, pausa, permisos, auditoría,
cancelación anterior al registro, fallos de envío, tarea obsoleta y seguimientos.
