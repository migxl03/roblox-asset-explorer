# Roblox Asset Explorer

Herramienta para buscar y descargar recursos de Roblox y prepararlos para Blender mediante GitHub Actions.

## Uso rápido

En la pestaña **Actions** solo necesitas estos dos procesos:

1. **Descargar recursos de Roblox**: descarga recursos por ID y paquetes de avatares.
2. **Buscar recursos de Roblox**: busca modelos y MeshParts en Creator Store.

La descarga también conserva una casilla para buscar la biblioteca visual predefinida y un campo independiente para obtener vistas previas PNG de caras.

### Descargar recursos

1. Abre **Actions → Descargar recursos de Roblox → Run workflow**.
2. Pega los IDs de recursos en **IDs de recursos**. Puedes separarlos con comas, espacios o saltos de línea.
3. Si tienes un enlace compartido de un artículo o paquete de avatar, pégalo en **Enlaces compartidos de Roblox** (uno por línea). Debe tener `type=AvatarItemDetails`; el flujo consulta la API de enlaces compartidos de Roblox y obtiene el ID y el tipo del artículo. Para este paso necesitas configurar el secreto `ROBLOX_COOKIE`.
4. Si vas a descargar paquetes de avatares por ID, pega sus IDs en **IDs de paquetes** (uno por línea).
5. Para caras de catálogo, deja o modifica **IDs de caras**. Se guardan como PNG de referencia, no como cabezas 3D.
6. Deja el formato en **Automático** para que el programa detecte el tipo de recurso. Usa **Modelo** cuando quieras forzar la ruta de modelos.
6. Ejecuta el flujo y descarga el único ZIP final: `ROBLOX-ASSETS-BLENDER-READY.zip`.

Los recursos que fallen no deben confundirse con archivos válidos: revisa los informes por ID incluidos en el ZIP.

### Buscar recursos

1. Abre **Actions → Buscar recursos de Roblox → Run workflow**.
2. Escribe el nombre o descripción en **Consulta**.
3. Selecciona **Modelo** o **MeshPart** y la cantidad de resultados.
4. Ejecuta y descarga el artefacto **resultados-busqueda**.

## Configuración inicial

1. Crea una clave en Roblox Creator Dashboard con permiso **Creator Store Product → Read** (`creator-store-product:read`).
2. Para descargas que usan Asset Delivery, añade también el permiso `legacy-asset:manage`.
3. En GitHub abre **Settings → Secrets and variables → Actions**.
4. Crea el secreto `ROBLOX_API_KEY` y pega ahí tu clave.
5. Para resolver enlaces compartidos `AvatarItemDetails`, crea también el secreto `ROBLOX_COOKIE` con el valor de la cookie de sesión `.ROBLOSECURITY` de una cuenta Roblox iniciada.

**No compartas la cookie `.ROBLOSECURITY` en el chat, en capturas ni dentro del código.** Es una credencial de acceso a tu cuenta; guárdala únicamente como secreto privado de GitHub. La clave `ROBLOX_API_KEY` no sustituye esa sesión. Si la sesión caduca o Roblox la invalida, actualiza `ROBLOX_COOKIE`.

## Qué prepara para Blender

- **Cabello y mallas compatibles:** exportación a GLB y, cuando corresponde, OBJ + MTL + textura.
- **Modelos Roblox:** conversión de geometría compatible y descarga de dependencias de malla y textura.
- **Ropa clásica:** conserva las imágenes de plantilla para aplicarlas a un cuerpo con UV compatible.
- **Caras de catálogo:** las vistas previas PNG son imágenes de referencia; no son cabezas 3D ni texturas UV listas para aplicar.
- **Paquetes de avatar:** intenta ensamblar las 15 piezas R15 cuando Roblox proporciona todas las piezas y dependencias necesarias.

El ZIP final contiene las carpetas por tipo de recurso, un manifiesto y un archivo LEEME con información de importación.

## Límites importantes

- No todos los recursos de Roblox son públicos o descargables. Los recursos privados, retirados o restringidos se informan como no disponibles; no se eluden permisos.
- Los GLB estáticos no conservan automáticamente scripts, físicas, restricciones, pesos de rig ni animaciones.
- Los datos de skinning y FACS de cabezas dinámicas no se transfieren actualmente a animaciones GLB.
- Las conversiones dependen de que Roblox entregue la malla y sus texturas. No se inventan geometrías ni texturas faltantes.
- La validación comprueba archivos y geometría; no significa que Blender se haya abierto manualmente para cada recurso.

## Ejecución local

Instala dependencias con `python -m pip install -r requirements.txt`. Después configura `ROBLOX_API_KEY` como variable de entorno.

Búsqueda:

```bash
python search.py --query "messy hair" --category Model --limit 30
```

Descarga por lote:

```bash
python download_batch.py --ids "123456789,987654321" --asset-kind auto
```

## Referencia

API oficial: https://create.roblox.com/docs/cloud/reference/features/creator-store
