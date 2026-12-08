"""U+tv 홈페이지 채널 안내 (기준 편성표).

- 요청 주소·인자는 epg2xml LG 코드를 참고만 했다 (코드 복사 안 함, BSD 3-Clause):
  https://github.com/epg2xml/epg2xml/blob/main/epg2xml/providers/lg.py
- 한 주소가 두 가지를 준다
  - 인자 없이: 채널 목록(brdCntrTvChnlIDtoList, 347개 안팎) + 채널 장르(brdGnreDtoList) + 기본 채널의 편성
  - 채널 ID·날짜를 주면: 그 채널의 그날 편성(brdCntTvSchIDtoList) + 채널 목록(매번 중복)
- 오늘 포함 5일치, 방송마다 시작 시각만 있음
- 원본 저장량을 줄이려고 채널 목록은 하루 1번만 저장하고, 채널별 원본에서는 목록을 뺀다
"""

from datetime import date
from typing import Any

from . import SourceError
from .http import PoliteClient

URL = "https://www.lguplus.com/uhdc/fo/prdv/chnlgid/v1/tv-schedule-list"
REFERER = "https://www.lguplus.com/iptv/channel-guide"

CHANNEL_KEYS = ("brdCntrTvChnlIDtoList", "brdGnreDtoList")  # 채널 목록 원본에 남길 칸
SCHEDULE_DROP_KEYS = CHANNEL_KEYS  # 채널별 편성 원본에서 뺄 칸 (중복)


class UplusSource:
    name = "uplus"

    def __init__(self, client: PoliteClient | None = None):
        self.client = client or PoliteClient()

    def fetch_channels(self, day: date) -> dict[str, Any]:
        """채널 목록 원본 (채널·장르 칸만). 실패하면 SourceError."""
        data = self.client.get_json(URL, referer=REFERER)
        channels = data.get("brdCntrTvChnlIDtoList")
        if not isinstance(channels, list) or not channels:
            raise SourceError(f"U+ 채널 목록 응답에 채널이 없음 (키: {sorted(data)[:5]})")
        return {k: data.get(k) or [] for k in CHANNEL_KEYS}

    def fetch_schedule(self, channel_id: str, day: date) -> dict[str, Any]:
        """채널 하나의 그날 편성 원본 (중복 채널 목록은 뺌). 실패하면 SourceError."""
        params = {"urcBrdCntrTvChnlId": channel_id, "brdCntrTvChnlBrdDt": day.strftime("%Y%m%d")}
        data = self.client.get_json(URL, params=params, referer=REFERER)
        # 편성이 없는 채널도 이 칸은 있고 값이 [] 이다. 칸이 없거나 목록이 아니면 오류 응답으로 본다
        if not isinstance(data.get("brdCntTvSchIDtoList"), list):
            raise SourceError(f"U+ 편성 응답에 편성 목록이 없음: 채널 {channel_id} (키: {sorted(data)[:5]})")
        return {k: v for k, v in data.items() if k not in SCHEDULE_DROP_KEYS}

    @property
    def requests(self) -> int:
        return self.client.requests
