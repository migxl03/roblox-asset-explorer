# Roblox Asset Explorer

Search the official Roblox Creator Store from GitHub Actions using your Roblox Open Cloud API key.

## Setup

1. In Roblox Creator Dashboard, create an API key with **Creator Store Product → Read** (`creator-store-product:read`) for Marketplace/Creator Store metadata.
2. Add the **Asset Delivery** permission/scope **`legacy-asset:manage`** to the same key. This is required to obtain downloadable asset locations through the authenticated Asset Delivery API; Creator Store Product Read alone does not grant file-download access.
3. In this GitHub repository, open **Settings → Secrets and variables → Actions**.
4. Create a repository secret named `ROBLOX_API_KEY` and paste the key there. Never commit the key or put it in source code.
5. Open the **Actions** tab and select **Search Roblox Creator Store**.
6. Press **Run workflow**, enter a search phrase (for example `messy hair`), choose a category, and run it.
7. When it finishes, open the run and download the `creator-store-results` artifact.

**Important:** searching and reading an item's metadata are separate from downloading its original bytes. The downloader now identifies Avatar Marketplace assets, bundles, and Creator Store assets before selecting a route. A private, removed, moderated, or otherwise inaccessible asset is reported as unavailable; the tool does not bypass Roblox permissions. When Asset Delivery returns an authorization/permission error, check that the key has `legacy-asset:manage` and that Roblox grants that key access to the asset.

## What it does

- Calls Roblox's documented `POST /toolbox-service/v2/assets:search` endpoint.
- Saves the complete JSON response as an Actions artifact.
- Keeps the API key in the Actions secret and does not print it.

## Run locally

```bash
python -m pip install -r requirements.txt
export ROBLOX_API_KEY="your-key"
python search.py --query "messy hair" --category Model --limit 30
```

The search API returns asset metadata and result references. It does not guarantee that every asset can be downloaded or that source textures are available; asset access and reuse remain subject to Roblox permissions and the creator's settings.

API reference: https://create.roblox.com/docs/cloud/reference/features/creator-store


## Classic Roblox clothing support

The download workflow also supports classic 2D clothing:

- `classic-shirt`: classic shirt texture for torso and arms.
- `classic-tshirt`: classic T-shirt image overlay.
- `classic-pants`: classic pants texture.
- `auto`: detect whether Roblox delivered an image or another asset.

Choose the format in **Actions → Download Roblox Asset → Run workflow**. The workflow accepts either an asset ID or a Roblox Marketplace share URL; the shirt link supplied for this task is prefilled. Choose `classic-shirt` and leave the asset ID blank. For classic clothing, the artifact includes the untouched original downloads plus a clearly named `classic-clothing-<asset-id>.png/jpg` texture and a JSON report. Import the image into Blender as a material texture on a compatible avatar/body mesh with the matching UV layout; classic clothing itself does not contain a standalone 3D mesh.


## Bundle and Blender export support

The **Download Roblox Asset** workflow accepts an individual asset ID, a bundle ID, or a Marketplace URL. For avatar bundles it calls the public Catalog API `GET /v1/bundles/{bundleId}/details`, downloads each returned entry whose type is `Asset`, and follows asset references for mesh and texture dependencies.

The downloader preserves original payloads and identifies common Blender formats (`.blend`, `.glb`, `.gltf`, `.fbx`, `.obj`, `.stl`, `.ply`, `.dae`, `.abc`, `.usd`, `.usda`, `.usdc`). Recognized native files are copied unchanged into `downloads/blender-ready/`. Static Roblox FileMesh v4.00/v4.01 and Draco-compressed v7.00 meshes with a discovered image dependency are converted to textured `.glb` and `.obj + .mtl + .png`.

Important limits: this is not a universal Roblox rig/animation converter. v7 skinning/FACS data is detected but exported geometry is static; v4 skinned meshes, automatic full avatar rig assembly, unsupported bundle entry types, and missing/permission-restricted dependencies are reported rather than fabricated. A GLB reader validation is not the same as opening the file in the Blender application.


### Roblox mesh compatibility

- FileMesh v4.00/v4.01: static geometry and texture export to GLB and OBJ/MTL/PNG.
- FileMesh v7.00: chunked COREMESH v2 decoded with DracoPy; geometry, UVs and normals are exported with the associated texture.
- v7 SKINNING and FACS chunks are detected and reported, but their bone weights, skeleton and facial animation data are not yet transferred into the exported GLB. These outputs are static meshes, not animated/rigged avatars.
- The converter reopens each GLB with trimesh and checks geometry counts and embedded texture dimensions. This is file-level validation, not a claim that Blender itself was launched.

The v7 decoder uses the DracoPy package (MIT-compatible dependency); install it through `requirements.txt`.


## Download several Roblox assets in one run

Open **Actions → Download Roblox Asset → Run workflow**. Leave **Search all** off and paste IDs into **asset_ids**, separated by commas, spaces, semicolons, or new lines, for example:

```text
123456789, 987654321, 456789123
```

The batch downloader removes duplicates, validates each ID, downloads each item independently into `downloads/<asset-id>/`, and writes `downloads/batch-summary.json` plus a per-item `download.log`. A failed item does not prevent the remaining IDs from being attempted. Up to 50 unique IDs are accepted per run. Leave bundle fields blank for ordinary asset IDs; bundle IDs are a separate optional input.

The selected **Asset format** applies to every ID. Use `auto` for normal mixed inputs; Asset Explorer queries catalog metadata and routes Marketplace Assets, Marketplace Bundles, and Creator Store assets separately. Select a classic clothing type only when all IDs are classic shirt, T-shirt, or pants assets. The workflow uploads the results as one ZIP artifact.

Each ID gets an `asset-<id>-report.json` even when its first download request fails. The batch summary includes detected item type, asset type, status, conversion status, error category, and a concise error message. This prevents a failed API response from disappearing into an unhelpful single-line log.


## One-click Blender package

After a batch download, Asset Explorer creates **one file**: `ROBLOX-ASSETS-BLENDER-READY.zip`. This is the only artifact to download when you want to use the results in Blender.

Inside the ZIP:
- `Heads/`: validated `.glb` head meshes (for the DynamicHead IDs supplied in the workflow).
- `Textures/`: texture images when the source asset supplies them; the GLB also embeds its texture when supported.
- `Roblox-Originals/`: original RBXM/FileMesh and related source files, including Default Mood sources, kept as source backups.
- `manifest.json` and `LEEME.txt`: item list, validation details, unavailable IDs, and simple Blender import instructions.

**Important for these 11 IDs:** Roblox identifies nine of the requested items as DynamicHead bundles. They are heads, not full-body avatars. The GLBs contain the static head geometry and texture. Facial bones, skin weights, FACS poses, and animated Default Mood behavior are not currently transferred into GLB animation/shape keys; their original Roblox files are kept in `Roblox-Originals/`. The two IDs Roblox reports as not found are listed in the manifest and are not replaced with invented geometry.

To use a head, unzip the package, open Blender, choose **File → Import → glTF 2.0**, and select a file from `Heads/`.

## Static Roblox model conversion

The model converter accepts text RBXMX and binary RBXM files. Binary RBXM is identified by its full magic header (it must not be treated as XML merely because the signature begins with `<roblox`). The downloader scans decompressed binary Content properties for `MeshId` and `TextureID` references, downloads those dependencies, and passes the dependency folder to the model converter.

Supported static geometry includes BasePart blocks, balls, cylinders, wedges, SpecialMesh primitives, and FileMesh-backed MeshParts/SpecialMeshes when their original FileMesh dependencies can be resolved. Unsupported CSG/Union and Truss geometry is listed in the conversion report instead of being silently replaced by a cube. Model reports contain the geometry count, dependencies used, skipped invisible parts, unsupported geometry, and GLB reopening validation. A partial model is marked `3d-model-partial`.

Binary and XML model exports are static: scripts, runtime behavior, physics, constraints, rig weights, skeletons, and animation are not transferred. The converter does not invent missing meshes or textures. GLB reopening checks file structure and geometry with trimesh; it is not a Blender application launch test.

### More resilient downloads and batches

- Asset downloads retry network errors, HTTP 429 and transient 5xx responses with bounded backoff and `Retry-After` support.
- Bundle metadata downloads use the same bounded retry policy for transient Roblox service errors.
- Multi-ID runs keep each item's original files and per-item log. The batch report distinguishes `success`, `partial`, `failed`, and `invalid`; generated paths are rebased to the final `downloads/<asset-id>/` artifact folders.
- In the workflow, explicitly entered bundle IDs, asset IDs, and share URLs take priority over the prefilled batch IDs. This means you can use a bundle without first clearing the default ID list.
- The test workflows compile all Python modules and run the full unit test suite. Push validation also includes smoke integration for Man/Woman R15 bundles and the XML/binary model examples `104517099` and `5057028564`.


### Blender smoke validation

On pushes to `main`, the validation workflow downloads the real XML model `104517099` and binary model `5057028564`, verifies their GLB geometry with trimesh, then imports both files into Blender in background mode using `validate_blender_glb.py`. The Blender smoke test checks that Blender creates mesh objects with non-empty polygons and finite vertex coordinates. This integration test covers those two fixtures; other user-supplied assets still receive the converter's file-level validation unless separately run through Blender.


### Additional input handling

- Asset signature detection distinguishes binary RBXM from XML and recognizes UTF-8 BOM-prefixed RBXMX files.
- WebP image dependencies are identified and passed through the model texture pipeline when they are explicitly referenced. Classic clothing images are normalized to PNG for broader Blender compatibility.
- Mesh conversion rejects invalid or non-finite vertices, invalid UV arrays, and face indices outside the vertex array before exporting.
