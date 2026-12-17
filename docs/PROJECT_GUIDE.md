# Guía técnica y operativa del Simulador PMP

## 1. Propósito del proyecto

El Simulador PMP es una aplicación web desarrollada con Python, Flask y PostgreSQL. Permite administrar preguntas, crear cuentas de estudiantes, presentar prácticas y simulacros, revisar respuestas y consultar el rendimiento por estudiante, ruta y temática.

El proyecto está organizado así:

- `app.py`: crea la aplicación Flask, define rutas, permisos, reglas de negocio y consultas principales.
- `conexion.py`: configura y abre conexiones PostgreSQL.
- `schema_postgres.sql`: define tablas, restricciones, índices, funciones y disparadores.
- `templates/`: contiene las páginas HTML de estudiantes, Owner, Administradores y pruebas.
- `static/`: contiene estilos y JavaScript de interacción.
- `tests/test_app.py`: contiene pruebas unitarias e integración con PostgreSQL.
- `scripts/create_owner_secure.py`: crea el Owner inicial mediante una conexión remota segura.
- `examples/`: contiene plantillas JSON y XLSX para importar preguntas.
- `render.yaml`: configura el despliegue en Render.

## 2. Requisitos

Necesitas:

- Python 3.11 o superior.
- PostgreSQL.
- Acceso a una base de datos PostgreSQL nueva o destinada al proyecto.
- Un entorno virtual de Python.
- Dependencias indicadas en `requirements.txt`.

El proyecto no usa SQLite para la aplicación. Todas las operaciones reales se realizan en PostgreSQL.

## 3. Instalación local

Desde PowerShell, ubicado en la raíz del proyecto:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Configura la conexión:

```powershell
$env:DB_HOST = "localhost"
$env:DB_NAME = "simulador_pmp"
$env:DB_USER = "postgres"
$env:DB_PASSWORD = "TU_CONTRASEÑA"
$env:DB_PORT = "5432"
$env:SIMULADOR_SECRET_KEY = "una-clave-segura-y-aleatoria"
```

También puedes configurar `DATABASE_URL`, `POSTGRES_URL` o `POSTGRES_URL_NON_POOLING`. Cuando existe una URL, tiene prioridad sobre los parámetros `DB_*`.

Comprueba la conexión:

```powershell
python .\conexion.py
```

Inicia la aplicación:

```powershell
python app.py
```

La aplicación normalmente queda disponible en `http://127.0.0.1:5000`.

## 4. Creación de la base de datos

Primero crea una base vacía:

```sql
CREATE DATABASE simulador_pmp;
```

Después inicializa el esquema:

```powershell
python -m flask --app app init-db
```

`init-db` ejecuta el contenido de `schema_postgres.sql`, crea las tablas, catálogos y restricciones, y agrega los valores iniciales de dominios, metodologías y dominios ECO.

La inicialización es idempotente: puede ejecutarse varias veces sin duplicar tablas o catálogos. No se cargan preguntas de demostración.

### Tablas principales

- `users`: cuentas con UUID, datos personales, correo, contraseña y rol.
- `user_profiles`: perfil, fecha de registro, último ingreso y estado del estudiante.
- `super_users`: cuentas Owner/Administrador, estado y datos empresariales.
- `questions`: contenido base de cada pregunta.
- `question_performance_domains`: dominio PMBOK de cada pregunta.
- `question_eco_domains`: dominio ECO de cada pregunta.
- `question_methodologies`: enfoque de desarrollo de cada pregunta.
- `manual_question_bank`: preguntas creadas manualmente.
- `automated_question_bank`: preguntas importadas o pendientes de aprobación.
- `exams`: pruebas iniciadas por estudiantes.
- `exam_questions`: preguntas asignadas a cada prueba y su posición.
- `exam_answers`: respuestas almacenadas.
- `user_question_states`: favoritos, pendientes y preguntas vistas por estudiante.

Cada pregunta debe tener exactamente una clasificación en cada eje: dominio de desempeño, dominio ECO y metodología.

## 5. Creación del Owner

El Owner es la única cuenta principal con acceso a la administración de Administradores. No existe una contraseña predeterminada.

### Método recomendado

Ejecuta:

```powershell
python -m flask --app app create-owner
```

El asistente solicita:

- Nombre de usuario.
- Primer nombre.
- Segundo nombre opcional.
- Primer apellido.
- Segundo apellido opcional.
- Documento opcional.
- Teléfono principal con código de país.
- Teléfono secundario opcional.
- Correo electrónico.
- Contraseña de al menos diez caracteres.

La contraseña se guarda únicamente como hash de Werkzeug. El sistema impide crear un segundo Owner.

### Creación segura desde un entorno remoto

Para una base Neon:

```powershell
python .\scripts\create_owner_secure.py
```

El script:

1. Obtiene `DATABASE_URL`, `POSTGRES_URL` o `POSTGRES_URL_NON_POOLING`.
2. Solicita la URL de forma oculta si ninguna está configurada.
3. Valida que el host sea remoto y que la conexión use TLS.
4. Muestra únicamente host y base de datos.
5. Solicita confirmación explícita.
6. Comprueba la conexión.
7. Ejecuta el asistente `create-owner`.

No escribas la URL o contraseña en archivos versionados.

### Alternativa mediante SQL

La aplicación también permite crear el Owner con SQL, pero requiere generar primero un hash:

```powershell
python -c "from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass('Contraseña del Owner: ')))"
```

El hash se inserta en `users.password_hash`. Después se crean el perfil y el registro de `super_users` con rol `Owner`. La operación debe ejecutarse dentro de una transacción y nunca debe guardar la contraseña en texto plano.

## 6. Roles y permisos

### Estudiante

- Inicia sesión con correo y contraseña.
- Puede iniciar prácticas y simulacros.
- Puede consultar sus preguntas, respuestas, favoritos y resultados.
- No puede acceder a rutas administrativas.
- No puede registrarse públicamente.

### Administrador

- Puede crear y desactivar estudiantes.
- Puede consultar el rendimiento de estudiantes.
- Puede crear y editar preguntas.
- Puede importar preguntas JSON/XLSX.
- Puede aprobar o rechazar preguntas automáticas.
- No puede crear, modificar o eliminar Administradores.

### Owner

- Tiene todos los permisos de Administrador.
- Puede crear, activar, desactivar y eliminar Administradores.
- Es la única cuenta que puede administrar esas cuentas.

Las rutas administrativas usan `admin_required` y `owner_required`. Estas funciones verifican primero que exista una sesión activa y después comparan el rol almacenado en la base.

## 7. Inicio de sesión y seguridad

El flujo de autenticación funciona así:

1. El usuario envía correo y contraseña.
2. La aplicación consulta `users`, `user_profiles` y `super_users`.
3. Se verifica que la cuenta esté activa.
4. Se compara la contraseña con el hash almacenado.
5. Se guarda `user_id` en la sesión Flask.
6. Owner y Administradores son enviados al panel administrativo.
7. Los estudiantes son enviados a su dashboard.

La aplicación:

- Usa cookies HTTP-only y SameSite `Lax`.
- Usa CSRFProtect en formularios.
- Guarda una clave secreta persistente.
- Bloquea agentes de usuario móviles.
- Normaliza teléfonos con código de país.
- Evita registrar estudiantes desde rutas públicas.

`SIMULADOR_SECRET_KEY` debe ser estable en producción. Cambiarla invalida sesiones y tokens CSRF existentes.

## 8. Administración de estudiantes

La página **Estudiantes y rendimiento** permite:

- Crear estudiantes mediante el botón **Crear estudiante**.
- Buscar por nombre, usuario, documento o rendimiento.
- Ordenar por usuario más reciente o antiguo.
- Ordenar por mayor o menor número de pruebas.
- Mostrar activos o inactivos primero.
- Activar o desactivar cuentas.
- Abrir el rendimiento individual.

El formulario de creación exige:

- Usuario de 3 a 40 caracteres.
- Nombre y primer apellido.
- Correo válido.
- Teléfono principal internacional.
- Contraseña de al menos diez caracteres.
- Confirmación de contraseña coincidente.

Los datos opcionales incluyen segundo nombre, segundo apellido, documento y teléfono secundario.

## 9. Rendimiento de estudiantes

La página de rendimiento muestra:

- Número de pruebas finalizadas.
- Promedio global.
- Número total de pruebas.
- Rendimiento acumulado por:
  - Dominios de desempeño.
  - Dominios ECO.
  - Enfoques de desarrollo.
- Últimas 12 pruebas, paginadas.

El puntaje de una prueba se calcula con:

```text
respuestas correctas × 100 / preguntas totales
```

El promedio global es el promedio de los puntajes de las pruebas finalizadas. El rendimiento por temática acumula todas las respuestas finalizadas de cada categoría.

Las pruebas activas no muestran resultado final. Solo se puede abrir el detalle cuando están completadas o expiradas.

## 10. Bancos de preguntas

La aplicación admite siete tipos:

- `multiple_choice`: una respuesta correcta.
- `multiple_responses`: dos o tres respuestas correctas.
- `case_set`: caso con tres a cinco subpreguntas.
- `visual_based`: pregunta con imagen.
- `drag_drop`: emparejamiento.
- `hotspot`: selección de una zona en una imagen.
- `pull_down`: párrafo con campos desplegables.

Las preguntas manuales pueden usar cualquiera de los siete tipos. Las preguntas importadas masivamente están limitadas a `multiple_choice` y `multiple_responses`.

Los bancos manual y automático muestran diez preguntas por página. Las entradas se presentan desde la más reciente, conservando el orden de ingreso. Cada banco ofrece paginación independiente y filtros por texto, tipo, estado, ruta y temática.

Cada pregunta requiere:

- Enunciado.
- Opciones.
- Respuesta correcta.
- Explicación.
- Dominio de desempeño.
- Dominio ECO.
- Metodología.

## 11. Crear preguntas manualmente

Desde **Bancos de preguntas**, selecciona **Agregar pregunta manual**.

El formulario cambia sus campos según el tipo seleccionado:

- `multiple_choice`: cuatro opciones y un índice correcto.
- `multiple_responses`: cuatro opciones y dos o tres índices correctos.
- `case_set`: caso y entre tres y cinco subpreguntas.
- `visual_based`: cuatro opciones, imagen y texto alternativo.
- `drag_drop`: conceptos, destinos y correspondencias.
- `hotspot`: imagen, texto alternativo y zona porcentual.
- `pull_down`: opciones y marcadores `[[blank]]`.

Las imágenes aceptadas son PNG, JPG y WebP, con límite global de 5 MB. Se almacenan en `static/uploads/questions`.

En producción con sistemas de archivos temporales, usa almacenamiento externo para evitar perder imágenes al reiniciar el servicio.

## 12. Importación masiva JSON/XLSX

Desde **Bancos de preguntas**, usa **Cargar preguntas JSON/XLSX**.

### Campos obligatorios

Cada registro debe contener:

- `prompt`: enunciado.
- `question_type`: `multiple_choice` o `multiple_responses`.
- `options`: exactamente cuatro opciones.
- `correct_answers`: una respuesta o varias respuestas correctas.
- `explanation`: explicación.
- `performance_domain`: identificador válido.
- `eco_domain`: identificador válido.
- `methodology`: identificador válido.

Los índices comienzan en `1`. También se aceptan letras `A`, `B`, `C` o `D`.

### Identificadores técnicos en inglés

Los campos de clasificación deben recibir exactamente los identificadores indicados a continuación. No uses las etiquetas en español, nombres con mayúsculas, espacios ni variaciones como `Agile` o `Hybrid` por separado.

#### `performance_domain`

| Identificador | Nombre en español |
| --- | --- |
| `governance` | Gobernanza (Governance) |
| `scope` | Alcance (Scope) |
| `schedule` | Cronograma (Schedule) |
| `finance` | Finanzas (Finance) |
| `stakeholders` | Interesados (Stakeholders) |
| `resources` | Recursos (Resources) |
| `risk` | Riesgos (Risk) |

#### `eco_domain`

| Identificador | Nombre en español |
| --- | --- |
| `processes` | Procesos |
| `people` | Personas |
| `business_environment` | Entorno de Negocio |

#### `methodology`

| Identificador | Nombre en español |
| --- | --- |
| `predictive` | Predictivo |
| `agile_hybrid` | Ágil/Híbrido |

Los identificadores `agile` y `hybrid` no son válidos por separado. La aplicación agrupa ambos enfoques en `agile_hybrid`.

#### `question_type`

| Identificador | Tipo de reactivo |
| --- | --- |
| `case_set` | Case/Scenario Set |
| `visual_based` | Visual-Based |
| `multiple_choice` | Multiple Choice |
| `multiple_responses` | Multiple Responses |
| `drag_drop` | Drag and Drop |
| `hotspot` | Hotspot |
| `pull_down` | Pull-Down List |

Para la importación masiva JSON/XLSX, `question_type` admite únicamente `multiple_choice` y `multiple_responses`. Los demás tipos requieren el formulario administrativo o una configuración JSON específica.

### JSON

El archivo puede contener una lista directa:

```json
[
  {
    "prompt": "Pregunta",
    "question_type": "multiple_choice",
    "options": ["A", "B", "C", "D"],
    "correct_answers": [2],
    "explanation": "Explicación",
    "performance_domain": "governance",
    "eco_domain": "people",
    "methodology": "predictive"
  }
]
```

O un objeto con una lista en `questions`:

```json
{
  "questions": []
}
```

### XLSX

La primera fila debe contener los encabezados:

```text
prompt
question_type
options
correct_answers
explanation
performance_domain
eco_domain
methodology
```

Cada fila siguiente representa una pregunta. Las opciones y respuestas pueden escribirse:

- Como JSON: `["A","B","C","D"]`.
- Separadas por `|`: `A|B|C|D`.

Ejemplos disponibles:

- [Plantilla JSON](../examples/question_import_template.json)
- [Plantilla XLSX](../examples/question_import_template.xlsx)

### Validación y transacción

La importación:

1. Lee el archivo.
2. Valida todas las filas.
3. Rechaza tipos diferentes de los dos permitidos.
4. Exige exactamente cuatro opciones.
5. Exige una respuesta para `multiple_choice`.
6. Exige dos o tres respuestas para `multiple_responses`.
7. Valida los tres tags.
8. Inserta todas las preguntas dentro de una transacción.
9. Revierte todo si una fila falla.

Las preguntas importadas quedan:

- Pendientes de aprobación.
- Inactivas.
- Disponibles para edición y revisión administrativa.

## 13. Aprobación de preguntas automáticas

El listado administrativo muestra las preguntas importadas con su estado de validación:

- `pending`: pendiente.
- `approved`: aprobada.
- `rejected`: rechazada.

Al aprobar:

- `validation_status` cambia a `approved`.
- `status` cambia a `active`.
- La pregunta se activa en `questions`.

Al rechazar:

- `validation_status` cambia a `rejected`.
- `status` cambia a `inactive`.
- La pregunta no se selecciona en pruebas.

## 14. Prácticas y simulacros

### Práctica corta

Permite elegir:

- 15 o 30 preguntas.
- Ruta PMBOK, ECO o metodología.
- Una categoría para rutas de selección única.
- Varias categorías para dominios de desempeño.

Las preguntas se seleccionan por etiquetas y deben estar activas.

### Simulacro oficial

Permite elegir:

- 60 preguntas.
- 180 preguntas.

El sistema aplica cuotas configuradas por dominio ECO y metodología. La cantidad de tiempo es 69 segundos por pregunta.

### Inicio de una prueba

El proceso:

1. Valida la longitud y filtros.
2. Comprueba disponibilidad.
3. Selecciona preguntas.
4. Inserta `exams`.
5. Inserta `exam_questions` con posiciones.
6. Redirige a la primera pregunta.

### Respuestas

El sistema guarda respuestas con `exam_answers`. Para formatos complejos usa `response_json`; `selected_option` conserva compatibilidad con formatos simples.

La navegación puede:

- Guardar y avanzar.
- Guardar y retroceder.
- Marcar una pregunta para revisar.
- Guardar automáticamente.
- Finalizar por acción del usuario.
- Finalizar al agotarse el tiempo.

Las preguntas sin respuesta o marcadas quedan pendientes.

### Finalización

Al finalizar:

- La prueba pasa a `completed` o `expired`.
- Se registra `ended_at`.
- Se actualiza `user_question_states`.
- Se incrementa el conteo de preguntas vistas.
- Se guardan pendientes según el estado de la respuesta.

## 15. Banco personal

Cada pregunta usada se agrega al banco personal del estudiante. La página permite filtrar por:

- Todas.
- Usadas.
- Pendientes.
- Sin responder.
- Favoritas.

También permite filtrar por ruta, temática y fecha. Las respuestas anteriores se muestran junto con la clave correcta y la explicación.

## 16. Revisión de respuestas

La revisión permite consultar:

- Todas las respuestas.
- Correctas.
- Incorrectas.
- Pendientes.
- Sin responder.

Los formatos complejos muestran opciones, respuestas seleccionadas y claves correctas según su estructura.

## 17. Interfaz y JavaScript

`templates/base.html` contiene:

- Cabecera.
- Navegación según rol.
- Mensajes flash.
- Pie institucional.
- Carga global de estilos y zona horaria.

Los scripts principales:

- `timezone.js`: mantiene el horario del navegador.
- `exam.js`: temporizador, navegación y autosave.
- `practice.js`: configuración de prácticas.
- `question-form.js`: muestra campos según tipo de pregunta.
- `admin-banks.js`: filtros y diálogo de importación.
- `admin-users.js`: diálogo de creación de estudiantes.
- `admin-administrators.js`: diálogo de creación de Administradores.

Los diálogos usan el elemento HTML `<dialog>` y no sustituyen el listado principal.

## 18. Zona horaria

La aplicación usa `America/Bogota` como zona predeterminada. El usuario puede enviar una cookie `simulador_timezone`; el filtro `datetime` convierte los timestamps a esa zona.

Los timestamps se almacenan como segundos Unix en columnas `DOUBLE PRECISION`.

## 19. Despliegue

### Generar `SIMULADOR_SECRET_KEY`

`SIMULADOR_SECRET_KEY` protege las sesiones y los tokens CSRF. Debe tener un valor estable y mantenerse igual entre los reinicios y las instancias del servicio. Para generar una clave desde PowerShell, ejecuta:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Copia únicamente el valor mostrado, sin comillas ni espacios, y agréguelo al proveedor de despliegue:

- En Render, abre **Environment** del servicio y crea o actualiza la variable `SIMULADOR_SECRET_KEY` con ese valor.
- En Vercel, abre **Project Settings → Environment Variables**, crea `SIMULADOR_SECRET_KEY` y selecciona los entornos donde se desplegará la aplicación.
- Después de modificar una variable de entorno, vuelve a desplegar el proyecto.

No publiques la clave en el repositorio, en mensajes ni en archivos versionados.

### Obtener `DATABASE_URL` desde Neon

Neon no proporciona esta URL directamente al enlazar el proyecto por sí solo: debe copiarse manualmente desde la configuración de conexión de la base.

1. Ingresa a Neon y abre el proyecto que contiene la base del simulador.
2. Selecciona la rama y la base de datos que utilizará la aplicación.
3. Abre la opción **Connect** o **Connection Details**.
4. Selecciona una cadena de conexión compatible con PostgreSQL/Python, normalmente con formato `PostgreSQL`.
5. Copia el valor completo de la URL de conexión. Debe ser una URL similar a:

```text
postgresql://USUARIO:CONTRASENA@HOST.neon.tech/NOMBRE_BASE?sslmode=require
```

La URL debe incluir el usuario y la contraseña de la conexión, el host de Neon, el nombre de la base y `sslmode=require`. El nombre de usuario puede aparecer como parte de la cadena o como otro campo en el panel de Neon; en ambos casos debe usarse el usuario creado para esa base.

Agrega la URL copiada al proveedor de despliegue como la variable `DATABASE_URL`:

- En Render, abre **Environment** del servicio, crea `DATABASE_URL`, pega la URL completa y guarda los cambios.
- En Vercel, abre **Project Settings → Environment Variables**, crea `DATABASE_URL`, pega la URL completa y selecciona los entornos de despliegue.
- Si Neon muestra también `POSTGRES_URL`, puedes usar ese nombre en Vercel o Render únicamente si el proveedor permite definir variables manualmente; la configuración aceptada por la aplicación es `DATABASE_URL` o `POSTGRES_URL`.

No uses el host, usuario, contraseña o nombre de base por separado si vas a configurar `DATABASE_URL`: deben permanecer juntos en la URL completa. Después de guardar las variables, vuelve a desplegar y ejecuta `python -m flask --app app init-db` si necesitas inicializar el esquema antes de crear el Owner.

### Render

`render.yaml` define:

- Servicio web Python.
- Comando de instalación: `pip install -r requirements.txt`.
- Comando de inicio con Gunicorn.
- Variable `DATABASE_URL`.
- Variable `SIMULADOR_SECRET_KEY` generada automáticamente.

Después del despliegue:

```powershell
python -m flask --app app create-owner
```

### Vercel

Configura:

- `DATABASE_URL` o `POSTGRES_URL`.
- `SIMULADOR_SECRET_KEY`.

La base se inicializa en la primera solicitud. El sistema de archivos temporal no debe usarse para almacenar imágenes permanentes.

## 20. Pruebas

Ejecuta todas las pruebas:

```powershell
python -m unittest discover -s tests -v
```

Para pruebas de integración, configura:

```powershell
$env:TEST_DATABASE_URL = "postgresql://USUARIO:CLAVE@localhost:5432/simulador_pmp_test"
```

Cada prueba crea un esquema independiente y lo elimina al terminar.

Las pruebas cubren:

- Configuración de base de datos.
- Conexión PostgreSQL.
- Roles y permisos.
- Creación de estudiantes.
- Filtros y ordenamiento.
- Importación JSON/XLSX.
- Tipos de pregunta.
- Validación de respuestas.
- Prácticas y simulacros.
- Revisión y banco personal.
- Rendimiento por ruta y temática.

## 21. Mantenimiento

### Agregar un tipo de pregunta

Debe actualizarse en:

1. `QUESTION_TYPES` en `app.py`.
2. `schema_postgres.sql`.
3. `save_admin_question`.
4. `question_interaction_config`.
5. `parse_exam_response`.
6. `exam_response_is_correct`.
7. `format_exam_answer`.
8. `question-form.js`.
9. Plantillas de examen y revisión.
10. Pruebas relacionadas.

### Agregar una categoría

Actualiza:

- `PERFORMANCE_DOMAINS`, `ECO_DOMAINS` o `METHODOLOGIES`.
- Los catálogos en `schema_postgres.sql`.
- Los formularios que usan esas variables.
- Las cuotas si afecta simulacros oficiales.
- Las pruebas de clasificación.

### Cambiar el esquema

Usa migraciones controladas. No borres tablas ni datos sin respaldo. Las columnas nuevas deben conservar compatibilidad con registros existentes.

### Revisar errores

Consulta:

- Logs de Flask/Gunicorn.
- Código de error PostgreSQL.
- Estado de la sesión.
- Permisos de usuario.
- Valores de variables de entorno.
- Validación de archivos importados.

No uses respuestas de respaldo silenciosas. Los errores deben mostrarse al usuario o registrarse con contexto.

## 22. Convenciones del código

- Usa nombres descriptivos en español para mensajes visibles.
- Mantén los comentarios próximos al bloque que explican.
- Valida datos antes de insertar.
- Usa transacciones para operaciones relacionadas.
- Reutiliza funciones de puntuación y validación.
- No uses `as any` ni conversiones inseguras.
- Mantén el acceso administrativo protegido por decoradores.
- Añade una prueba para cada comportamiento nuevo.
- Conserva compatibilidad con PostgreSQL.

## 23. Solución de problemas

### `ModuleNotFoundError`

Reinstala dependencias dentro del entorno activo:

```powershell
python -m pip install -r requirements.txt
```

### No conecta a PostgreSQL

Revisa:

- Variables de entorno.
- Host, puerto y base.
- Usuario y contraseña.
- TLS en URLs remotas.
- Permisos del usuario.

### El Owner no se crea

Comprueba:

- Que no exista otro Owner.
- Que el correo y usuario sean únicos.
- Que la URL remota use TLS.
- Que el usuario tenga permisos para crear tablas y registros.

### Una pregunta no aparece en pruebas

Comprueba:

- `active = 1`.
- Estado aprobado si proviene del banco automático.
- Un tag válido en cada eje.
- Disponibilidad suficiente para los filtros.

### El XLSX no se importa

Comprueba:

- Extensión `.xlsx`.
- Primera fila con encabezados exactos.
- Una fila por pregunta.
- Cuatro opciones.
- Respuestas válidas.
- Identificadores de categorías existentes.

### Error 500 en rendimiento

Comprueba que las consultas incluyan los campos usados por `summarize_student_exams`:

- `id`.
- `requested_count`.
- `status`.
- `started_at`.
- `ended_at`.
- `question_id`.
- `question_type`.
- `options_json`.
- `correct_answer_json`.
- `correct_option`.
- `response_json`.
- `selected_option`.

## 24. Alcance actual

El sistema no incluye:

- Generación real de preguntas con IA.
- Registro público de estudiantes.
- Preguntas de demostración automáticas.
- Almacenamiento externo de imágenes configurado por defecto.
- Integración con proveedores de identidad externos.

La arquitectura permite ampliar estas funciones sin cambiar el flujo básico de autenticación, roles y pruebas.
