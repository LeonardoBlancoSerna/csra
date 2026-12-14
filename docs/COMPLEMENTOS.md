# Complementos de CSRA

CSRA distribuye complementos como archivos ZIP con extensión `.csraplugin`.
La instalación valida rutas, tipos y tamaños, y extrae el paquete a
`%APPDATA%\CSRA\addons\<id>`. Se requiere reiniciar CSRA para activar los
complementos de reglas. Instala solo paquetes de fuentes confiables.

## Recursos: formato 1

Los complementos de recursos usan `format_version: 1` y no contienen código.
El manifiesto `manifest.json` está en la raíz y comparte paquete con el recurso
que declara:

```json
{
  "format_version": 1,
  "id": "org.example.tema",
  "name": "Tema de ejemplo",
  "version": "1.0.0",
  "type": "sound_theme",
  "entry": "sounds"
}
```

### Traducciones gettext

Usa `type: "translation"`, el código de idioma en `locale` (`es`, `en`,
`es_ES`, etc.) y un catálogo GNU gettext compilado en
`locale/<idioma>/LC_MESSAGES/csra.mo`. `entry` debe coincidir con esa ruta.
El paquete solo puede contener el manifiesto y ese catálogo `.mo`.

### Temas de sonidos

Usa `type: "sound_theme"` y `entry: "sounds"`. Incluye WAV PCM en `sounds/`;
se aceptan nombres como `button.wav`, `link.wav`, `editabletext.wav`,
`listitem.wav` y `treeviewitem.wav`. Los archivos ausentes usan el sonido de
respaldo del lector. Cada tema debe incluir al menos un WAV.

## Reglas CSRA: formato 2

La primera versión del lenguaje CSRA es un lenguaje de reglas acotado, no una
interfaz para ejecutar programas Python, Rust o Lua. Los scripts solo pueden
reaccionar al foco y pedir voz fija, un sonido de rol o un pitido. Su sintaxis
acepta varias formas equivalentes inspiradas en Python,
Lua y Rust; esto no ejecuta esos lenguajes ni incorpora sus APIs. No hay
variables, bucles, importaciones, acceso a archivos/red, llamadas nativas ni
texto dinámico del elemento enfocado. Los eventos de controles protegidos no
se entregan a los complementos.

### Bloques por sangría (estilo Python)

```text
on focus when role == "button" and editable == false:
    say "Botón enfocado"
    sound button

on focus when role == "link":
    sound link
```

### Bloques `do` / `end` (estilo Lua)

```text
on focus when role == 'button' and editable == false do
    speak('Botón enfocado')
    play_sound('button')
end
```

### Bloques con llaves y `&&` (estilo Rust)

```text
on_focus(when role == "button" && is_editable == false) {
    speak("Botón enfocado");
    sound("button");
}
```

Reglas del lenguaje:

- Los bloques pueden usar encabezados `on focus ...:` (acciones sangradas),
  `on focus ... do` / `end`, o `on_focus(...) {` / `}`. Los bloques explícitos
  requieren su terminador; en bloques sangrados, las acciones mantienen una
  misma sangría de espacios.
- Las condiciones permitidas son comparaciones `==` o `!=` de `role` con una
  cadena, o de `editable`/`protected` con un booleano. Se combinan con `and` o
  `&&`; también se aceptan los alias `is_editable` e `is_protected`.
- Las acciones equivalentes son `say "texto"`, `speak("texto")`,
  `sound button`, `sound("button")`, `play_sound("button")`, `beep` y
  `beep()`. `say`/`speak` solo anuncia texto literal de 1–256 caracteres; no
  interpola variables. Se pueden separar varias acciones de una línea con `;`.
- Los comentarios de línea empiezan con `#` o `--`.
- Se permiten hasta 32 reglas y un máximo total de 8 acciones por evento.
  Los programas fuente tienen un límite de 16 KiB; CSRA activa como máximo
  32 complementos de reglas.

Prueba el código fuente sin instalarlo, usando un evento simulado:

```powershell
python -m csra.pluginlang test ejemplo.csras --role button --editable false --protected false
```

Compila y empaqueta el programa; el resultado es un complemento instalable:

```powershell
csra-plugin compile ejemplo.csras `
  --id org.example.focus `
  --name "Anuncios de foco" `
  --version 1.0.0 `
  --output ejemplo.csraplugin
```

Los complementos de reglas usan `format_version: 2` y contienen solamente
`manifest.json` y `program.csrb`. El compilador traduce el texto a bytecode
validado, comprimido y ofuscado. La ofuscación no es cifrado, no protege secretos
ni impide ingeniería inversa; el runtime valida igualmente la estructura,
limita el tamaño y acepta solo las operaciones documentadas. El intérprete
ejecuta el mismo bytecode en las pruebas y en CSRA.

## Compatibilidad y alcance

El directorio `source-nvda` usado para el análisis contiene el código del lector
NVDA, no paquetes de terceros `.nvda-addon`. En su arquitectura se observan
complementos Python con módulos globales, módulos por aplicación, sintetizadores
y controladores braille, además de traducciones, diccionarios, tablas braille y
sonidos. CSRA toma de esa arquitectura las ideas de manifiestos, eventos,
compatibilidad y recursos, pero este lenguaje no implementa esas APIs ni ofrece
paridad con NVDA.

El lenguaje se limita a las funciones actuales de CSRA: evento de foco, roles
expuestos por su UI Automation, voz y temas de sonido. No se pasan punteros COM
ni el texto del control al script. El formato 2 no tiene manifiesto de permisos;
las extensiones del formato 3 declaran y comprueban los permisos enumerados a
continuación.

## Extensiones organizadas: formato 3

El formato 3 introduce la estructura de extensión solicitada sin cambiar los
formatos 1 y 2 existentes. `type` debe ser `extension`, y `entry` señala el
script fuente principal dentro de `addon/`:

```json
{
  "format_version": 3,
  "id": "org.example.extension",
  "name": "Extensión de ejemplo",
  "version": "1.0.0",
  "type": "extension",
  "entry": "addon/main.csras"
}
```

```text
manifest.json
permisions.json
addon/
  main.csras
  install-actions.csras   (opcional)
doc/
  en/index.html
  es/index.html
```

`permisions.json` usa actualmente esta forma:

```json
{
  "format_version": 1,
  "permissions": ["focus.observe", "speech.speak", "sound.play", "sound.beep"]
}
```

Solo se aceptan los permisos indicados, y la instalación rechaza acciones que
no estén cubiertas por el manifiesto: `say` requiere `speech.speak`, `sound`
requiere `sound.play` y `beep` requiere `sound.beep`. `focus.observe` es
obligatorio para el script de foco. El consentimiento de instalación sigue
siendo decisión del usuario; declarar un permiso no habilita capacidades que
CSRA todavía no implementa.

Los scripts `.csras` se distribuyen como texto fuente legible y se validan y
compilan en memoria al cargarse. Continúan sujetos al lenguaje restringido del
formato 2; este formato no ejecuta Python, Rust, Lua, comandos del sistema ni
código nativo.

La documentación debe incluir al menos un `doc/<idioma>/index.html`, codificado
en UTF-8. CSRA intenta el idioma del sistema, luego su idioma base (por ejemplo,
`es` para `es_MX`) y finalmente `en`. La abre en un diálogo con
`wx.html2.WebView` (motor web del sistema). Para mantener el contenido local,
el validador rechaza scripts, recursos, estilos embebidos y enlaces externos;
se admiten enlaces internos a fragmentos. Si no hay documentación en ninguno
de esos idiomas, CSRA informa que no está disponible.

El archivo opcional `addon/install-actions.csras` admite únicamente líneas
`announce "mensaje"` (o `say "mensaje"`), hasta cuatro mensajes de 256
caracteres. Se muestran al usuario después de instalar. No puede ejecutar
comandos, acceder al sistema de archivos ni efectuar otras operaciones durante
la instalación. Este límite mantiene el punto de extensión hasta que el
lenguaje tenga un modelo de permisos y APIs de ciclo de vida más amplio.
