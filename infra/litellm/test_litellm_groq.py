import os
from pathlib import Path

from dotenv import load_dotenv

import httpx
from langchain_groq import ChatGroq


load_dotenv(Path(__file__).resolve().with_name(".env"))

def rewrite_path(request: httpx.Request) -> None:
    if request.url.path == "/openai/v1/chat/completions":
        request.url = request.url.copy_with(path="/v1/chat/completions")


async def rewrite_path_async(request: httpx.Request) -> None:
    rewrite_path(request)


model = ChatGroq(
    model="groq-llama",  # model_name in your LiteLLM config
    base_url="http://localhost:4000",  # No /v1 suffix
    api_key=os.environ["LITELLM_API_KEY"],
    max_retries=0,
    http_client=httpx.Client(
        event_hooks={"request": [rewrite_path]},
    ),
    http_async_client=httpx.AsyncClient(
        event_hooks={"request": [rewrite_path_async]},
    ),
)

print(model.invoke("Say hello").content)