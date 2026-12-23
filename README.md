# Roblox Asset Explorer

Search the official Roblox Creator Store from GitHub Actions using your Roblox Open Cloud API key.

## Setup

1. In Roblox Creator Dashboard, create an API key with **Creator Store Product → Read** permission.
2. In this GitHub repository, open **Settings → Secrets and variables → Actions**.
3. Create a repository secret named `ROBLOX_API_KEY` and paste the key there. Never commit the key or put it in source code.
4. Open the **Actions** tab and select **Search Roblox Creator Store**.
5. Press **Run workflow**, enter a search phrase (for example `messy hair`), choose a category, and run it.
6. When it finishes, open the run and download the `creator-store-results` artifact.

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

The selected **Asset format** applies to every ID. Use `auto` for normal assets; select a classic clothing type only when the IDs are classic shirt, T-shirt, or pants assets. The workflow uploads the results as one ZIP artifact.
