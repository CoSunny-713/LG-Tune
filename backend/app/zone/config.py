"""ZONE 숫자 (⚠ 표시는 임시값, 시험으로 맞출 것)."""

MIN_WATCH_MIN = 5  # 이보다 짧게 본 기록은 무시 (팀 엔진과 같은 기준)
CAP_MIN = 30  # 한 편 무게는 머문 시간, 30분에서 멈춤

# 어제 본 것 따라가기 (jinhyeok D104 → 그대로 옮김, 12/8 사용자 "늦어도 하루 뒤엔")
RECENT_DAYS = 3
RECENT_BASE_DAYS = 21  # 평소 비율 = 그 앞 ~ 21일 (새로 보기 시작한 것만 밀려고)
RECENT_DECAY = 0.6  # 어제 1.0, 그제 0.6, 사흘 전 0.36
RECENT_FULL_MIN = 90  # ⚠ 최근 기록이 이만큼 돼야 다 반영
RECENT_MIN_MIN = 30  # ⚠ 이보다 적으면 안 씀 (어쩌다 한 편으로 흔들리지 않게)
RECENT_BOOST = 0.5  # ⚠ 늘어난 비율 1.0 일 때 가산점 (방송 점수는 0~1 대)

# 그분 취향 무게 (taste.py) — 12/8 가상 어르신 시험(app/zone/eval.py)으로 맞춤
TASTE_DAYS = 14  # 최근 며칠 기록
TASTE_DECAY = 0.35  # ⚠ 어제 1, 그제 0.35 … → 취향이 바뀌면 이틀 안에 '나의 ZONE' 1위가 따라감
SERIES_FULL = 60  # ⚠ 한 프로그램 무게가 이만큼이면 '즐겨 본 프로그램' 가산 다 줌
SERIES_BOOST = 1.0  # ⚠ ZONE 안 즐겨 본 프로그램 가산 (팀 점수는 0~0.6 대)

# 숨겨 둔 ZONE(뉴스·드라마·예능·응원·운동)이 앞에 저절로 나오는 기준 (12/9 사용자 "원하는 것만 앞에 띄우기")
SHOW_MIN_WEIGHT = 120  # ⚠ 최근 TASTE_DAYS 일 그 테마 무게 합 (taste.weights, 조합 ZONE 재료 기준과 같은 값)
SHOW_MIN_DAYS = 2  # ⚠ 그리고 이만큼의 날 (하루 몰아 본 것으로 홈이 바뀌지 않게)
SHOW_TOP_MIN = 30  # ⚠ 또는 요즘 본 무게(by_theme, 어제 1·하루마다 ×0.35) 1위이고 이만큼 이상이면 바로 (취향이 바뀐 다음 날 따라가게)

# 취향 더하기·넓히기
SIGNAL_DAYS = 7  # ⚠ 고른 방향이 ZONE 을 미는 기간 (날마다 약해짐)
SIGNAL_BOOST = {"deeper": 1.0, "wider": 0.5}  # ⚠
FORK_MIN_ITEMS = 2  # 고를 세부 주제는 오늘 방송이 이만큼은 있어야

# 취향 더하기·넓히기 카드가 저절로 뜨는 때 (12/8 밤 사용자 기준). 하루 한 번 = 고르기(더 깊게·새롭게·그대로)는 하루 한 번
ASK_PROGRAM_MIN = 60  # ZONE 안 1시간 이상 방송을
ASK_FINISH_SHARE = 0.9  # ⚠ 끝까지 봤을 때 (이만큼 이상 머묾)
ASK_SHORT_MIN = 10  # 이보다 짧게 봤으면 안 뜸
ASK_NEXT_GAP_MIN = 5  # 같은 프로그램 다음 편이 이만큼 안에 이어지면 안 뜸 (1편 → 2편)
ASK_MAX_SKIPS = 2  # 무응답(건너뛰기 포함)이 이만큼 이어지면 그날은 안 뜸
ASK_COUNTDOWN_SEC = 30  # 건너뛰기 버튼이 차오르는 시간 (다 차면 무응답으로 넘어감)
SETTING_ASK = "setting:ask_taste"  # zone_settings.ref, hidden=True = '묻지 않기'

# 취향 조합 ZONE (jinhyeok D106, 12/8 사용자 "장르·자주 본 방송·요청하고 오래 머문 방송을 조합")
SUGGEST_DAYS = 14  # 최근 며칠 기록으로 보나
W_CHOSEN = 1.5  # ⚠ 직접 골라 본 방송
W_LONG = 1.3  # ⚠ 30분 이상 머문 방송
W_FREQ = 1.3  # ⚠ 같은 프로그램을 FREQ_DAYS 일 이상
FREQ_DAYS = 3
MIX_MIN_MINUTES = 120  # ⚠ 조합 재료 ZONE 마다 이만큼 (가중 머문 시간)
MIX_MIN_DAYS = 3  # ⚠ 그리고 이만큼의 날
MIX_OWN_SHARE = (
    0.2  # ⚠ 재료 테마마다 그 테마'만'인 방송으로 본 무게가 이 비율은 돼야 (12/8 시험: 요리만 좋아하는 분이
)
# 백반기행 같은 요리·여행 방송만 보고도 여행 조합을 권받던 것 — 한 테마 애호가 39% 가 조합 제안을 받음)
MIX_SUB_SHARE = 0.15  # ⚠ 조합 안 부 주제 비중이 이보다 작으면 그 조합은 안 권함 (주 주제 = 비중 1위, 12/9 사용자 비중 규칙)
MIX_MIN_ITEMS = 3  # 오늘 조합 편성이 이보다 적으면 제안 안 함 (콘텐츠 부족)
BRIDGE_BOOST = 0.3  # ⚠ 두 테마 이상에 걸친 방송을 조합 ZONE 에서 먼저
# 조합 ZONE 이름·소개 문구 = copy.json (6개 주제의 2·3개 조합 35가지, 12/8 밤 사용자 카피라이팅 요청)
REJECT_DAYS = 14  # 거절한 조합은 이만큼 다시 안 권함

# 이거 말고 딴 거 (service.other, 12/9): 같은 시각 그 ZONE 의 다음 후보로. 저장·학습 없음
OTHER_SOON_MIN = 5  # ⚠ 보던 방송이 이만큼 안에 끝나면 딴 방송으로 안 넘기고 다음 ZONE 칸을 기다림
OTHER_MIN_LEFT_MIN = 10  # ⚠ 남은 시간이 이보다 짧은 방송으로는 안 바꿈 (틀자마자 끝나지 않게)

# 하드 제외: 팀 v2 judge 의 빠진 이유 중 ZONE 에서도 빼는 것 (기준점 미만·채움 편성·아는 정보 없음은 ZONE 에선 넣음 —
# ZONE 은 테마 방송국이라 그날 개인 점수가 낮아도 테마에 맞으면 틀 수 있음)
HARD_OUT = ("기상 전·취침 후", "규칙으로 제외", "취침을 크게 넘김", "외국 의심 방송")
HARD_OUT_PREFIX = ("취향 밖",)

# ── 자동 편성: 실시간 적합 기준선 → 영상 채우기 → 광고 (⚠ 임시값) ──
FIT_MIN_SCORE = 0.24  # 실시간 방송은 점수(팀 점수 + ZONE 가산)가 이 이상일 때만
FIT_MIN_MIN = 15  # ⚠ 이보다 짧은 방송은 실시간 칸으로 안 씀

GAP_MIN_MIN = 5  # ⚠ 이보다 짧은 빈 구간은 안 채움
GAP_MAX_ITEMS = 3  # 한 구간에 영상 최대 개수
GAP_POOL = 30  # 구간마다 조합을 따져 볼 상위 영상 수 (계산량 제한)
LG_SHARE_MAX = 0.30  # LG채널은 그날 남는 시간의 이 비율까지
SWITCH_PENALTY = 6.0  # ⚠ 영상 하나 더 넣을 때마다 (점수×분 단위) → 긴 것 하나가 짧은 여러 개보다 유리
SOURCE_PENALTY = 4.0  # ⚠ 한 구간에서 출처(유튜브↔LG채널)가 바뀔 때마다
FILL_PER_MIN = (
    0.4  # ⚠ 구간을 많이 채울수록 (감점받은 영상이라도 빈 화면보다는 낫게 — 0.1 일 때 30분 넘는 구간이 남음)
)

VIDEO_BASE = 0.2  # 테마가 맞는 영상의 기본 점수
VIDEO_FACET_W = 0.5  # ⚠ 그분이 즐겨 본 세부 주제와 같음
VIDEO_SERIES_W = 0.8  # ⚠ 즐겨 본 프로그램의 영상
VIDEO_SIGNAL_W = 0.5  # ⚠ 고른 '더 깊게·새롭게' 주제 (SIGNAL_BOOST 를 곱함)
VIDEO_LG_BONUS = 0.2  # ⚠ LG채널을 조금 먼저 (LG_SHARE_MAX 안에서)
VIDEO_PERSON_JITTER = 0.25  # ⚠ 사람마다 다른 순서 (기록이 적어도 서로 다르게)
VIDEO_DAY_JITTER = 0.15  # ⚠ 날마다 다른 순서
VIDEO_REPEAT_DAYS = 3  # 지난 며칠 편성(같은 방식으로 다시 계산)에 나온 영상은
VIDEO_REPEAT_PENALTY = 0.6  # ⚠ 이만큼 감점
VIDEO_RECOMPUTE_DAYS = (
    0  # 다시 계산할 지난 날 수. 0 = 안 함 (켜면 요청마다 지난 날을 DB 에서 읽어 느림 — 지금은 돌려쓰기만)
)
VIDEO_ROTATE_PENALTY = (
    0.4  # ⚠ 영상을 (VIDEO_REPEAT_DAYS+1) 묶음으로 나눠 그날 묶음이 아니면 감점 (날마다 다른 묶음)
)

AD_BREAK_MAX_ITEMS = 2  # 광고 한 번에 최대 개수
AD_BREAKS_PER_HOUR_MAX = 2  # 한 시간(시각 기준)에 최대 횟수
AD_MIN_SEC = 15
AD_MAX_SEC = 60
AD_RESERVE_SEC = 60  # 영상 사이에 광고 자리로 비워 두고 조합을 고름
AD_SNAP_MIN = 5  # ⚠ 영상 뒤 남는 시간이 이 이하면 광고를 다음 실시간 시작에 맞춰 붙임
AD_SAMPLE_SEC = 30  # 광고 목록이 없을 때 '샘플 광고' 자리 길이

# 한쪽에 몰리지 않게: 한 프로그램·한 채널이 깨어 있는 시간에서 차지할 수 있는 비중 (실시간 + 영상 합산)
SERIES_SHARE_MAX = 0.35
# 한 세부 주제(facet: 취미·건강·트로트·국내여행 …)가 차지할 수 있는 비중 (모든 테마, 실시간 + 영상 합산)
# 0.25 로 했더니 추억 실시간이 절반으로 줄고 모든 테마의 빈 시간·영상 반복이 크게 늘어 0.35 (12/10)
FACET_SHARE_MAX = 0.35

# 추억 ZONE: 옛 것을 앞세우고, 최근 경연·예능 무대는 하루의 이 비율까지 (실시간 + 영상 합산)
SHOW_STAGE_SHARE_MAX = 0.30
# ⚠ 추억 ZONE 옛 가요·드라마 가산. 돌려쓰기 감점(0.4)보다 작게 — 크면 같은 옛 영상이 날마다 나옴
VIDEO_OLD_BONUS = 0.35
OLD_PATTERN = (  # 제목·프로그램·채널에서
    r"옛드|가요톱10|KPOP Classic|7080|레전드|가요무대|전원일기|수사반장|허준|대장금|사랑이 ?뭐길래|육남매|상도|서울의 ?달"
    r"|용의 ?눈물|태조 ?왕건|영웅시대|TV문학관|Drama Classic|그 시절|추억|옛 ?노래|흘러간"
)
STAGE_PATTERN = (  # 최근 경연·예능 무대
    r"미스터 ?트[롯로]|미스 ?트[롯로]|트[롯로] ?쇼|트롯랭킹|경연|서바이벌|오디션|트롯키친|디너쇼|금요일밤에|금타는 금요일|불후의 ?명곡"
    r"|사내라면|천만트롯|트롯라디오|현역가왕|가왕전|듀엣|가요제|TVCHOSUN MUSIC|MBN MUSIC"
)
