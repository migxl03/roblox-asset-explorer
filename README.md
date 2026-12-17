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
