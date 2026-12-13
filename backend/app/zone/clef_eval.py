"""Compare the voice rules and Clef 2 on synthetic utterances without operating a TV."""

import asyncio
import socket
import ssl
from time import perf_counter
from urllib.error import HTTPError, URLError

from . import smalltalk, voice
from .clef import ClefSettings, probability
from .voice_eval import ZONES

CASES = (
    ("내일은 여행 존이나 틀어 볼까 생각 중이야", False),
    ("우리 엄마가 자막 켜 달라고 하더라고", False),
    ("이 채널은 어제도 봤었어", False),
    ("아까 보던 것과 닮은 걸로 몇 개 더 찾아줘", True),
    ("여행 존 지금 틀어 줄 수 있겠나", True),
    ("배경에 깔리는 음악이 궁금해", True),
    ("지금 몇 시야", True),
    ("이거 혹시", True),
)


async def compare(config: ClefSettings) -> None:
    misses = [0, 0]
    interventions = [0, 0]
    for text, expected in CASES:
        result = await voice.understand(text, ZONES, screen="s03", program="한국인의 밥상")
        if result.say == voice.GUIDE:
            result = await smalltalk.answer(text, ZONES) or result
        existing = result.status in ("do", "confirm", "answer") or result.say != voice.GUIDE
        start = perf_counter()
        score = await asyncio.to_thread(probability, config, text, "s03", "한국인의 밥상", 5.0)
        decisions = (existing, score >= 0.5)
        for index, decision in enumerate(decisions):
            misses[index] += expected and not decision
            interventions[index] += not expected and decision
        print(f"{text} | 기대={expected} 규칙={existing} Clef={score:.3f} ({perf_counter() - start:.2f}s)")
    print(f"불필요한 개입 규칙/Clef: {interventions} | 놓친 요청 규칙/Clef: {misses}")


def main() -> None:
    config = ClefSettings(_env_file=".env")
    if not config.configured():
        raise SystemExit("CLOUDFLARE_ACCOUNT_ID와 CLOUDFLARE_API_TOKEN을 설정하세요.")
    try:
        asyncio.run(compare(config))
    except HTTPError as exc:
        raise SystemExit(f"Clef 2 HTTP 오류 {exc.code}") from None
    except URLError as exc:
        reason = exc.reason
        if isinstance(reason, socket.gaierror):
            message = "api.cloudflare.com 주소를 찾지 못했어요 (DNS 오류)."
        elif isinstance(reason, ssl.SSLError):
            message = "api.cloudflare.com의 TLS 연결을 확인하지 못했어요."
        elif isinstance(reason, TimeoutError):
            message = "Cloudflare 요청이 제한 시간 안에 응답하지 않았어요."
        else:
            message = f"api.cloudflare.com 연결 실패 ({type(reason).__name__})."
        raise SystemExit(f"Clef 2: {message}") from None
    except TimeoutError:
        raise SystemExit("Clef 2: Cloudflare 요청이 제한 시간 안에 응답하지 않았어요.") from None
    except (ValueError, KeyError, TypeError):
        raise SystemExit(
            "Clef 2: Cloudflare 응답에서 result.answers.respond_now.noul을 읽지 못했어요."
        ) from None


if __name__ == "__main__":
    main()
