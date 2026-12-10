"""Download a configuration file from a local model-repository service.

Run from ``services/gen3_ai_model_repo`` with ``DEBUG_SKIP_AUTH=true`` on the
running service. Upload ``config.json`` to the repository first, and set
``MODEL_REPO_ID`` and ``HF_ENDPOINT`` to the target repository and service:

    env -u HF_TOKEN -u HUGGING_FACE_HUB_TOKEN \
    MODEL_REPO_ID=transformers-example/repo \
    HF_HUB_DISABLE_IMPLICIT_TOKEN=true \
    HF_HUB_DISABLE_XET=true \
    HF_ENDPOINT=http://127.0.0.1:8000 \
    uv run --with huggingface-hub==2.2.0 python docs/transformers_example.py
"""

import os

from huggingface_hub import hf_hub_download

MODEL_REPO_ID = os.environ["MODEL_REPO_ID"]
HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "http://127.0.0.1:8000")

path = hf_hub_download(
    repo_id=MODEL_REPO_ID,
    filename="config.json",
    revision="main",
    endpoint=HF_ENDPOINT,
    token=False,
)
print(f"Downloaded file to: {path}")

with open(path) as f:
    print("\nFile contents:")
    print(f.read())
