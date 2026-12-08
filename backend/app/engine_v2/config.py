"""엔진 v2 숫자·목록은 전부 여기 한 곳에.

표기 규칙
- (가정): 근거 통계 없이 정한 값. 바꿔 보며 bench 로 확인할 대상
- (사실): 방송사·채널 분류처럼 공개된 사실
- 통계를 쓰면 출처 URL 을 같이 적는다 (지어내지 않음)

── 스위치 요약 (이름 = 기본값 · 효과는 bench/CHANGELOG.md, 변경 표는 bench/V2_CHANGES.md) ──
켜짐 (측정에서 효과가 확인된 것)
  FILTER_UNFIT = True               부적합(어린이·교육·외국어·성인) 방송은 좋아한다는 신호가 없으면 제외
  SLEEP_OVERRUN_MAX_MIN = 60        취침을 이만큼 넘게 끝나는 방송 제외 (None 이면 끔)
  ONE_AIRING_PER_SERIES = True      같은 시리즈는 하루 한 편(좋아하는 시리즈는 서로 다른 회차로 더)
  PERSONAL_FIRST = True             본 기록에 근거가 있으면 사전값이 개인 점수를 못 깎음
  GUARANTEE_BY_BUDGET = True        강한 선호 시리즈 보장을 시간 예산으로
  BINGE = True                      몰아보기: 본 날 하루 평균 횟수만큼 서로 다른 회차 (BINGE_UNKNOWN_EPISODES = False)
  FILL_WITH_CANDIDATES = True       빈 시간을 LG 콘텐츠보다 먼저 남은 후보로
  FOREIGN_3H = True                 외국 콘텐츠: 한글 비율·TMDB 제작 국가·채널 외국 비중
  DISCOVERY_SLOTS = 1               하루 1칸은 '좋아하는 인물이 나오는 기록에 없는 시리즈' 중 최고 점수 방송 (발견 슬롯)
  PRIOR_3H = True                   사전값에 본방·한글 제목, 인기는 순위 백분위 (재판정 통과)
꺼짐 (측정에서 효과가 없거나 검증용에서 나빠진 것 — 코드는 남김)
  SATURATE_TASTE = False            취향 포화 1-exp(-n/k)
  POPULARITY_3I = False             인기를 채널 수 순위 + 채움 편성 감점으로
  ROLE_WEIGHTING = False            출연 역할 가중
  DISLIKE = False                   명시 싫어함 감점 (측정에서 효과 없음)
  HABIT_FALLBACK = False            기록 없는 좋아하는 시리즈에 평소 본 시각 적용 (효과 없음)
  GRAPH = False                     출연자 그래프(개인화 페이지랭크)
  FOREIGN_BY_ORIGIN = False         TMDB 제작 국가로 외국 시리즈 판정 (낯선 방송 비율을 못 낮추고 좋아할 분만 줄어 꺼 둠)
"""

# ── 1단계: 후보 거르기 ──

# 취침 뒤로 이만큼 넘게 끝나는 방송은 후보에서 뺌 (가정: 60분까지는 '조금 늦게 주무셔도 되는' 정도로 봄)
SLEEP_OVERRUN_MAX_MIN: int | None = 60  # None 이면 끔

# 부적합(어린이·교육·외국어·성인) 방송은 좋아한다는 신호가 없으면 후보에서 뺌 (False 면 끔)
FILTER_UNFIT = True

# 부적합 콘텐츠: 좋아한다는 신호(본 기록·선호 프로·선호 인물)가 없으면 후보에서 뺌
# 어린이·교육 채널 (사실: 채널 이름 기준 분류)
KIDS_EDU_CHANNELS = frozenset(
    {"EBS English", "EBS+1", "EBS+2", "EBS2", "방송대학TV", "육아방송", "대교 뉴이프Plus"}
)
# 어린이·교육 제목 낱말 (가정: 편성표 제목에서 자주 보인 낱말을 손으로 모음)
KIDS_EDU_WORDS = (
    "키즈", "어린이", "유아", "동요", "뽀로로", "타요", "핑크퐁", "아기상어", "로보카",
    "초등", "중학", "고등", "수능", "교과서", "강좌", "파닉스", "만점왕", "시험대비", "왕초보 영어",
)  # fmt: skip
# 성인 제목 낱말 (가정). '성인가요' 는 트로트라 넣지 않음
ADULT_WORDS = ("19금", "에로", "성인영화", "성인 영화", "성인채널", "성인 채널")
# 외국어: 제목에 한글이 한 글자도 없으면 외국어 방송으로 봄 (가정: 한국어 자막·더빙 여부는 편성표에 없음)

# 같은 시리즈는 하루에 가장 점수 높은 방송 하나만 후보 (재방송·연속 편성 반복 막기)
ONE_AIRING_PER_SERIES = True

# ── 2단계: 점수 (신호마다 앎/모름) ──

# 신호 가중치 (가정: v1 config.WEIGHTS 를 그대로 가져옴, 합 1.0)
WEIGHTS = {"series": 0.30, "cast": 0.25, "genre": 0.15, "timeslot": 0.15, "fresh": 0.10, "family": 0.05}

# 모르는 신호를 채울 집단 평균 — 오늘 후보 중 그 신호를 아는 방송이 하나도 없을 때만 씀
# (가정: 시청자 집단 자료가 없어 정한 값. 이 경우 모든 방송이 같은 값이라 순위에는 영향이 없음)
POPULATION_MEAN = {"series": 0.05, "cast": 0.05, "genre": 0.3, "timeslot": 0.5, "fresh": 0.2, "family": 0.0}

# 시간대 습관이 이유 문장의 근거가 되려면 기록 기준 이 값 이상 (가정: 가장 자주 보는 시간대의 절반)
TIMESLOT_EVIDENCE_MIN = 0.5

# ── 3단계: 집단 사전값 (정보가 없는 시청자) ──

# 시간대(v1 구분: 아침 5~9시, 낮 9~17시, 저녁 17~21시, 밤 21~24시·0~5시)별 시니어 장르 선호 0~1
# (가정) 70세 이상의 시간대별·장르별 시청 통계를 찾지 못했다. 2026-12-04 검색에서 방송통신위원회
#  「방송매체 이용행태조사」 관련 기사들은 연령이 높을수록 TV 이용률이 높다는 내용뿐, 연령별 장르 교차표는 없었음
#  (원문 보고서 확인 필요). 아래 값은 '아침 뉴스·교양, 낮 드라마·교양, 저녁 뉴스·드라마, 밤 드라마·예능·트로트'라는
#  일반적인 편성 관행을 옮긴 가정이다.
SENIOR_GENRE_BY_BAND = {
    "아침": {"뉴스": 1.0, "교양": 0.8, "시사": 0.7, "건강": 0.7, "드라마": 0.5, "트로트": 0.5, "다큐": 0.5,
             "사극": 0.4, "요리": 0.4, "예능": 0.3},
    "낮": {"드라마": 0.9, "교양": 0.8, "건강": 0.8, "사극": 0.8, "트로트": 0.7, "다큐": 0.7, "요리": 0.6,
           "예능": 0.6, "뉴스": 0.6, "시사": 0.5},
    "저녁": {"뉴스": 1.0, "드라마": 0.9, "사극": 0.8, "시사": 0.7, "교양": 0.7, "트로트": 0.6, "예능": 0.6,
             "다큐": 0.5, "건강": 0.5, "요리": 0.4},
    "밤": {"드라마": 0.9, "예능": 0.8, "트로트": 0.8, "사극": 0.7, "시사": 0.6, "뉴스": 0.6, "다큐": 0.5,
           "교양": 0.5, "건강": 0.4, "요리": 0.3},
}  # fmt: skip
SENIOR_GENRE_OTHER = 0.2  # 표에 없는 장르(스포츠·영화·취미 등) (가정)

# 채널 등급 (사실: 지상파 KBS1·KBS2·MBC·SBS·EBS1, 종합편성채널 JTBC·MBN·채널A·TV조선. 값 크기는 가정)
CHANNEL_TIER = {
    "KBS1": 1.0, "KBS2": 1.0, "MBC": 1.0, "SBS": 1.0, "EBS1": 0.7,
    "JTBC": 0.8, "MBN": 0.8, "채널A": 0.8, "TV조선": 0.8,
}  # fmt: skip
CHANNEL_TIER_OTHER = 0.3  # 그 밖의 채널 (가정)
# 재방송이면 채널 등급 값에 곱함 (가정). 단, 그날 편성에 본방 정보(is_new·is_live)가 하나도 없으면 적용하지 않음
# — 지금 진열대는 is_new 가 모두 0 이라(load.py 가 수집 DB 의 재방송 표시를 옮기지 않음) 본방·재방을 구분할 수 없음
RERUN_FACTOR = 0.6

# 사전값 = 아래 무게로 섞은 0~1 (가정)
PRIOR_WEIGHTS = {"genre": 0.45, "channel": 0.25, "popular": 0.30}

# 개인 점수 비중 = 정보량 / (정보량 + PERSONAL_K), 정보량 = 기록 수 + SEED_ITEM_EQUIV × 설정 항목 수
PERSONAL_K = 3  # (3c, 가정) 기록 3건이면 개인 비중 0.5. 처음엔 v1 COLD_START_K 와 같은 10 이었음
SEED_ITEM_EQUIV = 5  # (3f, 가정) 설정 항목 하나 = 기록 5건만큼 믿음 → 설정 한 가지만 말해도 개인 비중이 사전값보다 큼 (PERSONAL_K=3 이면 0.62). 처음엔 3

# 기록이 없는 날의 탐색: 한 장르가 하루표 방송 시간의 이 비율을 넘으면 그 장르 점수를 깎고 다시 배치 (가정)
EXPLORE_MAX_GENRE_SHARE = 0.35
EXPLORE_PENALTY = 0.85
EXPLORE_ROUNDS = 6

# 사전값이 이유일 때 인기 대리 지표가 이 이상이면 "많은 분이 즐겨 보는 …" (가정)
POPULAR_REASON_MIN = 0.6

# ── 3c: 개인 우선 ──

# 기록(본 것)에 근거가 있는 시리즈·인물·장르가 있는 방송은, 집단 사전값이 섞여도 개인 점수보다 낮아지지 않게 함
PERSONAL_FIRST = True
# '강한 선호 시리즈': 직접 고른(chosen) 시청 시간이 이 이상인 시리즈 (가정) + 설정에서 말한 시리즈
STRONG_SERIES_MIN_WATCH_MIN = 60
STRONG_INCLUDE_SEED = True
# 강한 선호 시리즈는 그날 방송이 있으면 하루 최소 1번 넣음. 많이 겹치지 않게 상한 (가정)
MAX_GUARANTEED_SERIES = 12  # 안전 상한. 3i-1 이후 보장 개수는 시간 예산이 정함 (처음엔 4)

# ── 3d: 방송 시간 고르기 ──

# 같은 시리즈 방송이 여럿이면, 그 시리즈를 평소 본 시각(기록 시작 시각)에서 멀수록 점수를 깎음 (가정)
HABIT_PENALTY_PER_HOUR = 0.03
HABIT_PENALTY_MAX = 0.15
# 본방(재방송 표시가 없는 방송)을 재방송보다 조금 우선 (가정)
FIRST_RUN_BONUS = 0.03
# 좋아하는 시리즈(취향표 값 이 이상, 또는 강한 선호)는 '다른 회차'면 하루 2번까지. 두 번째는 감점 (가정)
FAV_SERIES_MIN = 0.5
MAX_AIRINGS_FAV = 2
SECOND_AIRING_PENALTY = 0.10

# ── 3e: 사람별 기준점·빈 시간 ──

# 고정 기준점(0.35) 대신, 그날 후보 점수의 이 분위 지점을 그 사람의 기준점으로 (가정). 기준점 위 방송이 먼저 배치됨
FLOOR_QUANTILE = 0.6
FLOOR_MIN = 0.15  # (가정) 점수가 전부 낮은 날에도 이 값 아래는 먼저 배치 대상이 아님
# 빈 시간은 LG 콘텐츠보다 먼저 남은 후보로 메움. 메울 후보는 그날 후보 점수의 이 분위 이상 (가정)
FILL_QUANTILE = 0.3
MIN_FILL_GAP_MIN = 15  # (가정) 이보다 짧은 빈 시간은 후보로 메우지 않음 (앞 채널 유지)

# ── 3f: 탐색 ──
# 장르 섞기(탐색)는 설정도 기록도 없을 때만. 설정이 하나라도 있으면 말한 취향을 따른다
EXPLORE_ONLY_WITHOUT_SETTINGS = True

# ── 3g: 부적합 판정을 채널 분류·시청 등급 기준으로 (제목 규칙은 보조) ──
# 어린이 채널: U+ 채널 장르(channels.category)가 이 값이거나 channels.is_kids (사실: U+ 분류)
KIDS_CATEGORY = "어린이/교육"
# 성인: programs.rating 이 이 값 (사실: 시청 등급 19세)
ADULT_RATING = "19세"
# 외국어: channels.is_foreign (방송 제목의 절반 이상에 한글이 없는 채널, 가정: bench/enrich.py FOREIGN_TITLE_SHARE)

# ── 3h: 외국 콘텐츠·인기·친숙 신호·평소 본 시각 ──

# 외국 콘텐츠 방송 단위 판정 (모두 가정). 좋아한다는 신호(시리즈·인물을 좋아함, 본 기록)가 없으면 후보에서 뺌 — 부적합과 같은 처리
FOREIGN_HANGUL_RATIO_MAX = 0.25  # 제목의 글자(한글+영문) 중 한글 비율이 이보다 낮으면 외국어 방송
KOREA_CODES = ("KR",)  # TMDB 제작 국가가 있고 여기에 없으면 외국 시리즈 (TMDB 연결 시리즈는 4.8%뿐)
CHANNEL_FOREIGN_SHARE_MIN = (
    0.5  # TMDB 로 제작 국가를 아는 시리즈 중 이 비율 이상이 외국 제작인 채널은 방송 전체를 외국 콘텐츠로 봄
)
CHANNEL_FOREIGN_MIN_MATCHED = 3  # 위 판단에 필요한 최소 시리즈 수

# 집단 사전값 구성 (3단계 PRIOR_WEIGHTS 를 대체, 가정): 합 1.0
PRIOR_WEIGHTS_3H = {"genre": 0.35, "channel": 0.20, "popular": 0.25, "first_run": 0.10, "korean": 0.10}
FIRST_RUN_UNKNOWN = 0.5  # 본방 여부를 모를 때 (재방송 표시가 없는 데이터)

# 좋아하는 시리즈를 본 기록이 없으면, 그 사람이 평소 TV 켜고 본 시각대(전체 기록의 시작 시각)로 시각 감점 (3d 보강, 가정)
HABIT_FALLBACK_FACTOR = 0.5

# ── 3h 부분 스위치 (분리 측정용: 켜면 3h, 끄면 3g 동작) ──
FOREIGN_3H = True  # False: 제목에 한글이 한 글자도 없을 때·is_foreign 채널만 외국어로 봄 (3g)
PRIOR_3H = True  # (3h 분리 측정에서는 되돌렸다가, 새 채택 기준(낯선 방송 30%↓)으로 재판정해 다시 켬) False: 3g 사전값 (장르·채널 등급·인기(최댓값 정규화), 재방송 감점)
# 평소 본 시각 우선(3h)은 HABIT_FALLBACK_FACTOR = 0 으로 끔

# ── 3i-1: 취향 점수 포화·보장 시간 예산 ──

# 취향 값 = 1 - exp(-n/k). n = 그 항목의 시청 가중치 합(직접 고름 1.0, 이어짐·추천 0.3, 오래된 기록일수록 반감)
# + 설정에서 말한 항목은 SEED_UNITS. 가장 많이 본 항목에 맞춰 나누는 정규화는 쓰지 않음 (덜 본 선호가 0 근처로 눌리던 것을 막음)
SATURATE_TASTE = False  # (3i-1 측정 뒤 되돌림: 검증용 고유 좋아할 분 453→429분) True: 포화식. False: v1 취향표(최댓값 정규화·설정과 기록을 비율로 섞음)
TASTE_K = {"series": 3.0, "cast": 4.0, "genre": 6.0}  # (가정) n 이 k 만큼이면 0.63, 2k 면 0.86
SEED_UNITS = 3.0  # (가정) 설정에서 말한 항목 하나 = 그 항목을 3번 본 것만큼
# 강한 선호 시리즈 보장: 개수(4개) 대신, 보장 방송 시간 합계를 그 사람이 평소 하루 보는 시간의 이 비율까지로
GUARANTEE_BY_BUDGET = True  # False: 예전처럼 최대 4개
GUARANTEE_BUDGET_SHARE = 0.5  # (가정)
DEFAULT_DAILY_WATCH_MIN = 240  # (가정) 시청 기록이 없을 때 하루 시청 시간(분)

# ── 3i-2: 몰아보기 ──

# 시청 기록에서 시리즈별 '본 날 하루 평균 시청 횟수'를 배워, 강한 선호 시리즈는 그만큼 서로 다른 회차로 하루표에 넣음
# (같은 회차는 1번, 회차를 모르면 방송 시각이 겹치지 않는 것만). 기록이 없으면 1번
BINGE = True
MAX_BINGE_AIRINGS = 6  # (가정) 하루 한 시리즈 최대 횟수
# (3i-2 측정 뒤 꺼 둠: 검증용 고유 좋아할 분 456→434분) True: 회차를 모르면 겹치지 않는 방송도 몰아보기에 씀
BINGE_UNKNOWN_EPISODES = False

# ── 3i-3: 인기 신호 교정 ──

# 인기 = 오늘 그 시리즈를 방송하는 서로 다른 채널 수의 순위 백분위 (본방 여부·지상파/종편 가산은 사전값의 다른 항목).
# 한 채널에서 하루 FILLER_AIRINGS 번 이상 반복되는 시리즈는 '채움 편성'으로 보고 인기에 FILLER_POP_FACTOR 를 곱함 (둘 다 가정)
# (3i-3 측정 뒤 되돌림: 검증용 고유 좋아할 분 455.6→447.2분, ±60 0.145→0.136)
POPULARITY_3I = False  # True: 서로 다른 채널 수 순위 + 채움 편성 감점. False: 3g·3h 인기(채널 수·방송 횟수)
FILLER_AIRINGS = 3
FILLER_POP_FACTOR = 0.3

# ── 4: 출연 역할 가중·명시 싫어함 감점 ──

# 인물 점수에 그 방송에서의 역할 무게를 곱함 (cast_roles). 역할 정보가 없으면 1.0 (가정: 진열대 cast 는 진행·고정만 들어 있어 게스트는 거의 안 나옴)
# (4단계 분리 측정 뒤 되돌림: 조정용 시리즈 챙김 0.651→0.622, 검증용 ±60 0.145→0.143)
ROLE_WEIGHTING = False  # True: 인물 점수에 역할 무게. 진열대 cast 에는 진행·고정만 있어 점수만 낮췄음
ROLE_WEIGHT = {"host": 1.0, "regular": 0.85, "guest": 0.3}

# 싫어함은 명시 신호만: feedback 의 dislike(안 볼래)·next(다른 거 틀어 줘)·help(도와줘 취소). 5분 미만 시청은 싫어함으로 쓰지 않음 (채널 돌리기와 구분 안 됨)
DISLIKE = False  # (측정에서 효과 없음: 모든 지표가 직전과 같아 꺼 둠. 실제 명시 신호가 쌓이면 켜 볼 것)
DISLIKE_FEEDBACK = {"dislike": 1.0, "next": 0.5, "help": 0.5}  # 가정
DISLIKE_K = 2.0  # 싫어함 값 = 1 - exp(-n/k) (가정)
DISLIKE_SERIES_PENALTY = 0.30  # 점수에서 빼는 크기 (가정)
DISLIKE_CAST_PENALTY = 0.10
DISLIKE_STRONG_BLOCK = 0.5  # 시리즈 싫어함 값이 이 이상이면 강한 선호 보장에서 뺌

# ── 5: 출연자 그래프 (개인화 페이지랭크) ──

# (5단계 측정 뒤 꺼 둠: 선호 인물 예측 조정용 0.282→0.307, 검증용 0.192→0.173)
GRAPH = False  # True: 출연자 그래프로 '좋아할 만한 인물' 점수. False: 그래프 없이 (4단계까지)
# 간선 무게: 그 시리즈에서의 역할 (가정). 게스트는 회마다 달라 약하게
GRAPH_ROLE_WEIGHT = {"host": 1.0, "regular": 1.0, "guest": 0.3, "former": 0.3, "check": 0.3}
GRAPH_ROLE_DEFAULT = 0.3
GRAPH_RESTART = 0.3  # (가정) 한 걸음마다 출발한 사람으로 되돌아갈 확률
GRAPH_ITERATIONS = 15
GRAPH_WEIGHT = 0.5  # (가정) 그래프로 새로 잡힌 사람 중 가장 높은 사람의 취향 값 (직접 본 사람은 1.0 쪽)

# ── 최종 구성 스위치 (요약은 파일 맨 위) ──
FILL_WITH_CANDIDATES = True  # 3e: 빈 시간을 LG 콘텐츠·채널 유지보다 먼저 남은 후보로 메움 (False 면 v1 처럼)
# TMDB 제작 국가(series.origin_country, 검색으로 96개 보강)가 한국이 아니면 외국 시리즈로 봄.
# 측정: 검증용 낯선 방송 0.197→0.199(안 내려감), 고유 좋아할 분 449→445분 → 꺼 둠. 데이터는 a_dev 에 남아 있음
FOREIGN_BY_ORIGIN = False
HABIT_FALLBACK = (
    False  # 3h: 좋아하는 시리즈를 본 기록이 없으면 평소 TV 보던 시각대로 감점 (측정에서 효과 없어 꺼 둠)
)

# 4-2: 채움 편성(한 채널에서 하루 FILLER_AIRINGS 번↑ 반복 + TMDB 미연결 + 출연진 없음 + 그 시청자 기록·설정에 없음)
# 처리: None=안 함, "penalty"=점수에서 FILLER_PENALTY 를 뺌, "drop"=후보에서 뺌
FILLER_MODE: str | None = None
FILLER_PENALTY = 0.3  # (가정)

# 4-3: 설정만 말한 첫날 — 설정에 있는 시리즈·인물·장르는 집단 사전값에 점수가 깎이지 않게(SEED_FIRST),
# 설정이 있으면 개인 점수 비중을 SEED_ALPHA_MIN 이상으로 (둘 다 기본 끔)
SEED_FIRST = False
SEED_ALPHA_MIN = 0.0  # (가정)

# 4-4: 발견 슬롯 — 하루 DISCOVERY_SLOTS 칸은 '좋아하는 인물이 출연하지만 기록에 없는 시리즈' 중 점수가 가장 높은 방송으로 (0 이면 끔)
DISCOVERY_SLOTS = (
    1  # (4-4 측정 뒤 채택: 발견 챙김 0.117→0.187, 검증 고유 분 −1.5%) 2칸은 0.209·−1.96%로 한계선
)

# 5-2a: 아는 정보가 거의 없는 방송(TMDB 미연결 + 출연진 없음 + 설명 없음 + 지상파·종편 아님)은, 그 시청자의 기록·설정 근거가 없고
# 점수가 KNOWN_ONLY_MAX_SCORE 이하면 후보에서 뺌 → 그 자리는 LG 콘텐츠나 남은 아는 방송으로 (None 이면 점수 조건 없음)
KNOWN_ONLY_FALLBACK = False
KNOWN_ONLY_MAX_SCORE: float | None = None  # (가정)

# 5-2c: 좁은 외국 의심 규칙 — 아래 셋을 모두 만족하는 시리즈는 후보에서 뺌 (기본 꺼짐; 사용자 규칙으로 고정한 시리즈는 제외)
#  (a) TMDB 매칭 실패: TMDB 미연결 + 제작 국가 모름 + 출연진 없음  (b) 같은 채널에서 하루 FOREIGN_SUSPECT_AIRINGS 번 이상  (c) 드라마·영화 장르
FOREIGN_SUSPECT = False
FOREIGN_SUSPECT_AIRINGS = 3
FOREIGN_SUSPECT_GENRES = ("드라마", "영화")

SWITCHES = (
    "FILTER_UNFIT", "ONE_AIRING_PER_SERIES", "PERSONAL_FIRST", "GUARANTEE_BY_BUDGET", "BINGE",
    "BINGE_UNKNOWN_EPISODES", "FILL_WITH_CANDIDATES", "FOREIGN_3H", "PRIOR_3H", "SATURATE_TASTE",
    "POPULARITY_3I", "ROLE_WEIGHTING", "DISLIKE", "HABIT_FALLBACK", "GRAPH", "FOREIGN_BY_ORIGIN", "SEED_FIRST", "KNOWN_ONLY_FALLBACK", "FOREIGN_SUSPECT",
)  # fmt: skip


def switch_state() -> dict[str, object]:
    """지금 켜짐·꺼짐 (bench 보고서·테스트가 씀)."""
    import sys

    me = sys.modules[__name__]
    return {name: getattr(me, name) for name in SWITCHES} | {
        "SLEEP_OVERRUN_MAX_MIN": me.SLEEP_OVERRUN_MAX_MIN,
        "FILLER_MODE": me.FILLER_MODE,
        "SEED_ALPHA_MIN": me.SEED_ALPHA_MIN,
        "DISCOVERY_SLOTS": me.DISCOVERY_SLOTS,
        "KNOWN_ONLY_MAX_SCORE": me.KNOWN_ONLY_MAX_SCORE,
    }
