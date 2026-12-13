"""Cloudflare decision adapter for already ambiguous voice requests."""

import asyncio
import json
import re
from functools import lru_cache
from urllib.error import URLError
from urllib.request import Request, urlopen

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ClefSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    cloudflare_account_id: str = ""
    cloudflare_api_token: SecretStr = SecretStr("")
    zone_clef_enabled: bool = False

    def configured(self) -> bool:
        return bool(
            re.fullmatch(r"[a-fA-F0-9]{32}", self.cloudflare_account_id)
            and self.cloudflare_api_token.get_secret_value()
        )


QUESTION = (
    "Does the viewer want the TV to respond now, by acting, answering, or asking a clarifying question? "
    "Do not count quoted speech, future plans, hypotheticals or comments as requests."
)


def probability(
    config: ClefSettings, text: str, screen: str | None, program: str | None, timeout: float
) -> float:
    account = config.cloudflare_account_id
    endpoint = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/@cf/cloudflare/clef-2"
    body = {
        "model": "clef-2",
        "state": {"utterance": text[:300], "screen": screen, "program": program},
        "questions": {"respond_now": {"type": "noul", "instructions": QUESTION}},
    }
    request = Request(
        endpoint,
        data=json.dumps(body, ensure_ascii=False).encode(),
        headers={
            "Authorization": f"Bearer {config.cloudflare_api_token.get_secret_value()}",
            "Content-Type": "application/json",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    value = payload["result"]["answers"]["respond_now"]["noul"]
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("Invalid Clef 2 response probability")
    return float(value)


@lru_cache(maxsize=1)
def configuration() -> ClefSettings:
    return ClefSettings(_env_file=".env")


async def should_keep_playing(text: str, screen: str | None, program: str | None) -> bool:
    config = configuration()
    if not config.zone_clef_enabled or not config.configured():
        return False
    try:
        score = await asyncio.wait_for(
            asyncio.to_thread(probability, config, text, screen, program, 1.0), 1.0
        )
    except (URLError, TimeoutError, ValueError, KeyError, TypeError):
        return False
    return score <= 0.10
