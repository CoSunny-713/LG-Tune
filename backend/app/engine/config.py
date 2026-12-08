"""엔진 숫자는 전부 여기 한 곳에. (규칙 설명: docs/명세.md 6절 + 반영 대기분 engine/명세_반영대기.md) 바꾸면 테스트도 같이 확인."""

# 규칙 1. 점수 가중치 (합 = 1.0)
WEIGHTS = {
    "series": 0.30,  # 시리즈
    "cast": 0.25,  # 출연자
    "genre": 0.15,  # 장르
    "timeslot": 0.15,  # 시간대 습관
    "fresh": 0.10,  # 새 회차·생방송
    "family": 0.05,  # 가족 추천
}

# 규칙 2-1. 완주 추정 가중치 (시청이 끝난 이유 별) — 시리즈 점수 = 신호 세기 × 이 값 × 반감기 (출연자·장르엔 안 씀)
END_REASON_WEIGHT = {
    "completed": 1.0,
    "power_off": 0.7,
    "channel_change": 0.4,
    "skipped": 0.2,
    "help_cancel": 0.1,
}
# 출연자 역할 무게 (역할 정보가 없으면 1.0)
CAST_ROLE_WEIGHT = {"host": 1.0, "lead": 1.0, "regular": 0.6, "guest": 0.3}
# 반복 거절 → 쉬어가기: 최근 14일에 같은 시리즈를 건너뜀·"됐다"로 3번 끝내면 세 번째부터 7일 쉼 (되돌리기 = user_rules unpause)
REJECT_REASONS = ("skipped", "help_cancel")
REJECT_WINDOW_DAYS = 14
REJECT_COUNT = 3
PAUSE_DAYS = 7
# 평가 반영 (F1, D59) ⚠ 임시값: 좋아요·싫어요 1건 = 시리즈 합에 ±1.0 × 반감기 (끝까지 직접 본 것 1번과 같은 크기)
RATING_WEIGHT = {"like": 1.0, "dislike": -1.0}
# 쉬어가기 셈 무게 (F1, D59) ⚠ 임시값: '다음에'는 '지금은 아님'이라 절반. feedback 이 없으면 REJECT_REASONS = 1.0
REJECT_FEEDBACK_WEIGHT = {"next": 0.5, "help": 1.0, "dislike": 1.0}
# 시간대 습관은 1시간 단위. 그 시각 기록의 반감기 무게 합이 이보다 적으면 4구간(아침·낮·저녁·밤) 값으로
TIMESLOT_HOUR_MIN_WEIGHT = 3.0

# 규칙 2. 신호 세기 (how_started 별)
SIGNAL = {
    "chosen": 1.0,  # 직접 고름 (말·리모컨)
    "continued": 0.3,  # 앞 방송에서 그냥 이어짐 (틀어만 놓기 의심)
    "plan": 0.3,  # 하루표 추천으로 봄 (추천만 보다 좁아지기 방지)
}
MIN_WATCH_MIN = 5  # 이보다 짧으면 무시 (채널 돌리다 잠깐)
# 머문 시간으로 관심도 (D89, 사용자 12/1 "한 채널 틀고 그 방송 체류 시간으로 측정하자"): 기록 무게 × min(1, 본 분 ÷ 이 값).
# 채널을 훑다가 6분 멈춘 것(0.2)과 30분 넘게 본 것(1.0)을 같은 크기로 배우지 않게. 0 이면 끔 (5분만 넘으면 전부 1.0). ⚠ 임시값
DWELL_FULL_MIN = 30

# 규칙 3. 본 날 기준 반감기 + 콜드 스타트
HALF_LIFE_VIEW_DAYS = 14  # TV를 본 날 14일 전 기록은 절반
MAX_AGE_DAYS = 60  # 달력으로 60일 넘은 기록은 버림
COLD_START_K = 10  # 기록 비중 = 횟수 / (횟수 + K)
NEUTRAL_TIMESLOT = 0.5  # 기록 없을 때 시간대 습관 기본값
# 관심사 맛보기 (D73, 임시값): 관심사를 바꾼 뒤 며칠은 새로 고른 장르를 '새로 추천'(S5) 1칸 자리에 먼저 넣어 봄.
# 취향 비중은 그대로 (시청 기록이 관심사보다 늘 큼). 어르신이 직접 바꾼 게 더 오래 감
TRIAL_DAYS = {"self": 14, "child": 7}  # pref_source → 바꾼 날부터 며칠
TRIAL_MAX_SEEN_SHARE = 0.10  # 이미 이 비율 이상 보는 장르는 맛보기 안 함 (하루표에 이미 나옴)
# 장르 노출 보정 (D57): 장르 = 본 횟수 ÷ (그 시각 편성 노출 기대 횟수 + 이 값). 드문 장르 1번 고른 게 1위가 되지 않게
GENRE_EXPOSURE_PRIOR = 1.0

# 시간대별 장르 습관 (D88, 생활 패턴 학습): "아침엔 뉴스, 저녁엔 드라마"를 기록에서 배움.
# 그 시각 장르 점수 = (1 − MIX) × 전체 장르 취향 + MIX × 기록 비중 × 그 시간대 장르 취향. 0 이면 끔 (전체 장르 취향만)
BAND_GENRE_MIX = (
    0.0  # 기본 끔: 켜면 기록 있는 분들의 하루표가 바뀌므로 사람이 정함 (권장 0.5, 잰 값은 PLAN.md D88)
)
BAND_GENRE_MIN_WEIGHT = (
    5.0  # 그 시간대 기록 무게 합(반감기만)이 이보다 적으면 그 시간대는 전체 장르 취향 그대로
)

# 시간대 구분 (시작 시각 기준, 0~5시는 밤)
TIME_BANDS = [("아침", 5, 9), ("낮", 9, 17), ("저녁", 17, 21), ("밤", 21, 24)]

# 규칙 5. 배치
THRESHOLD = 0.35  # 이 점수 미만은 하루표에 안 넣음
LENGTH_CAP_MIN = (
    60  # 배치 무게 = (점수 − 기준점) × min(방송 길이, 60분). 짧은 방송 쏠림·긴 방송 쏠림 둘 다 방지
)
MIN_CANDIDATES = (
    6  # 첫날처럼 정보가 적어 후보가 이보다 적으면, 점수 상위 6개까지는 후보로 인정 (첫날에도 하루표)
)

# 기대 시청 (D78): 배치 무게 = 그 방송을 직접 골라 볼 기대 횟수 (expect.py). 기록·켜짐 패턴이 있을 때만
EXPECTED_WATCH = False  # 확인용 200명에서 적중 차이 없음(6.3→6.3%) → 기본 끔. 실데이터에서 다시 재기
EXPECT_PREF_POWER = 2  # 같은 시각 방송끼리 나눌 때 내용 취향을 몇 제곱 (1~6 모두 비슷, 조정용 200명 기준)
PICK_RATE_DAYS = 14  # '직접 고르는 횟수/분'은 최근 며칠 기록으로
EXPECT_TIEBREAK = 1e-4  # 기대 횟수가 같을 때 예전 무게((점수−기준점)×길이)로 가름

# 선택 모형 학습 (D78, choice_model.py): 같은 시각 방송끼리 나누는 몫을 그분 기록으로 배움
CHOICE_MODEL = False  # 예측력은 오름(고른 방송 확률 5.5→7.6%), 적중은 +0.2%p(잡음 수준) → 기본 끔. 실데이터에서 다시 재기
CHOICE_MIN_EVENTS = 30  # 배울 선택이 이보다 적으면 학습 안 함 → 손 가중치
CHOICE_PRIOR_SERIES = 1.0  # 출발점: 전에 골라 본 시리즈 다시 고르기 무게 (log(1+횟수) 당)
CHOICE_RIDGE = 3.0  # 출발점으로 당기는 세기. 조정용 90명 예측 로그우도로 고름 (0.3·1 은 과적합, 3·10 비슷)
CHOICE_NEWTON_STEPS = 12
CHOICE_JUST_STARTED_MIN = 10  # '방송 시작 직후' 특징: 시작 뒤 이 분 안에 고름

# 학습한 순위 모델 점수 꽂기 (D95, ml/): "off" = 엔진 점수 그대로, "rank" = Profile.ml_scores 순서로 엔진 점수를 다시 나눔
# 가상 어르신으로만 학습·시험함 → 기본 끔. 실제 시청 기록으로 다시 재서 오를 때만 켬 (ml/rank.py)
ML_SCORE_MODE = "off"

# 자주 보는 채널 (D96): 점수 = (1 − 무게) × 기존 점수 + 무게 × 그 채널을 골라 본 정도(0~1, 가장 자주 본 채널 = 1)
# 0 = 끔 (점수·하루표가 D96 전과 똑같음). 12/3 사용자 결정으로 0.2 로 켬: 통계에 맞춘 가상 세계에서 하루표 적중 9.5 → 13.0%,
# 요인이 없는 세계에서 손해 없음, 실제 편성 하루표 706개 필수 규칙 위반 0. 채널 습관의 세기는 가정값 → 실제 시청 기록이 오면 다시 잼 (ml/rank.py)
CHANNEL_WEIGHT = 0.2

# 규칙 6. 빈 시간
SHORT_GAP_MIN = 20  # 이보다 짧은 빈 시간은 앞 채널 그대로(기상 직후엔 비움), 이상이면 LG채널·VOD

# 규칙 7. 하루 틀 = TV 켜짐 패턴 (tv_pattern.py). 신호 세기와 상관없이 켜져 있던 시간 전부 (5분 미만·취소만 제외)
ON_HIGH = 0.6  # 그 시각 TV 켜짐 비율이 이 이상 = '높음' → 빈 시간에 배경 편성(앞 채널 유지·취향 LG)
ON_MID = 0.25  # 이 이상 = '중간' → 빈 시간은 MID_FILL_MAX_MIN 분 이하로만 / 미만 = '낮음' → 쉬는 시간. 시청 시간대 = 중간 이상
MID_FILL_MAX_MIN = 20  # '중간' 시각의 빈 시간 채우기 최대 길이
PATTERN_RECENT_DAYS = 14  # 켜짐 패턴은 최근 14일 기록으로
PATTERN_MIN_DAYS = 7  # 기록 있는 날이 이보다 적으면 패턴 모름 → 기상~취침 전부 '중간', 하루 시간은 기본값
FOCUS_SIGNALS = ("chosen", "plan")  # 집중 시청(pick) 상한 = 직접 고름·추천으로 본 시간의 하루 평균 (결정 D25)
WATCH_SHARE_SIGNALS = ("chosen",)  # 장르별 실제 시청 비율(기준표 S2)은 직접 고른 시청만
DEFAULT_BUDGET_MIN = 240  # 패턴을 모를 때 하루 시간 상한 (4시간)
# 첫 주 하루표 (D87, 사용자 12/1 "첫날에 4칸이면 볼 게 없다"): TV 켜짐 패턴을 모르는 동안(기록 있는 날 < PATTERN_MIN_DAYS)은
# 언제 켜실지 모르므로 기상~취침 전체를 채운다. 방송 칸(pick)은 그대로 DEFAULT_BUDGET_MIN 안, 나머지는 '고루 채우기'(gaps._explore_fill).
# 시청률 같은 "많이들 보는 방송" 근거 데이터가 없어 인기 순으로 고르지 않는다 — 장르를 고루 보여 주고 반응으로 배움.
COLD_FILL = True  # False 면 예전 규칙 (패턴 모름 = 하루 240분, 빈 시간은 20분까지만)
# 고루 채우기에서 장르별 시간 몫 ∝ (1 − 기록 비중) + 이 값 × 그 장르 취향 점수. 고루 보여 주는 몫은 기록이 쌓일수록 줄고, 취향 점수의 관심사 비중은 기록이 쌓일수록 줄어듦
# (COLD_START_K) → 첫날은 고른 관심사가 눈에 띄게 많고, 볼수록 기록에서 배운 장르로 옮겨 감.
# 오늘 편성에 장르가 17개일 때 관심사 1개 ≈ 하루의 1/4, 2개 ≈ 40%, 3개 ≈ 절반. ⚠ 임시값
COLD_TASTE_GAIN = 4.0
COLD_SMOOTH_MIN = 60  # 몫 계산의 여유분(분): 하루 시작에 모든 장르 몫이 0 이 되지 않게
COLD_FRESH_BOOST = 1.5  # 새 회차·생방송은 몫을 이만큼 더 (재방송보다 본방 먼저). ⚠ 임시값
COLD_UNKNOWN_MAX_MIN = 90  # 취향을 모르는 장르는 이보다 긴 방송을 뒤로 (처음 보는 장르 2시간짜리가 저녁을 다 쓰지 않게). ⚠ 임시값
COLD_SKIP_GENRES = ("어린이",)  # 고루 채우기에서 빼는 장르 (어르신 서비스. 직접 보시면 기록으로는 배움)
BUDGET_LOWER_RATIO = 0.7  # 하한(표시만) = 상한 × 0.7. 이보다 짧으면 확인 화면에 "짧음" 표시

# 기준표 S1. 오늘의 대표 방송: 시리즈 취향 1위가 이 점수 이상이고 오늘 시청 시간대 안에 새 회차가 있을 때만
REPRESENTATIVE_MIN_SERIES = 0.5

# 기준표 S2·S4. 다양성 (넘치면 그 장르 무게를 깎아 다시 배치)
GENRE_SHARE_MIN_COUNT = 3  # 대표 방송·챙겨 줘를 뺀 방송이 이보다 적으면 장르 비율은 '해당 없음'
GENRE_SHARE_MAX = 0.5  # 한 장르 ≤ max(이 값, 그분 실제 시청 비율). 대표 방송·챙겨 줘 제외
STREAK_MAX = 2  # 같은 장르 연속 허용 칸 수 (3칸째부터 감점)
REPLAN_PENALTY = 0.7  # 넘친 장르·3연속 칸의 배치 무게에 곱하는 값
REPLAN_DROP_FACTOR = 0.1  # 장르 비율(S2) 감점이 이 아래로 쌓인 후보는 다시 배치할 때 뺌 (무게가 0 보다 크면 DP 가 예산이 남는 한 계속 넣기 때문)
MAX_REPLANS = 20  # 다시 배치 최대 횟수 (그래도 못 지키면 규칙 위반이 가장 적은 결과)

# 기준표 S9. LG 콘텐츠
LG_SCORE_RATIO = 0.8  # LG 콘텐츠는 취향 점수 ≥ 기준점 × 0.8 인 것만
LG_SHARE_MAX = 0.3  # 하루표 전체 시간 중 LG 콘텐츠 비율 상한
# (E2) 빈칸 후보 방송이 기준점(THRESHOLD) 미만이면 그 칸은 LG 콘텐츠로. 다시 배치로도 장르 상한을 못 맞추면 넘기는 칸을 다른 장르 LG 로
SWAP_OVER_CAP_TO_LG = True

# 기준표 S8. 채널 전환 줄이기 (동점 규칙): 점수 차가 이 이내면 지금 채널의 다음 방송
CHANNEL_TIE_SCORE = 0.1
# 틀어 두는 시각 (결정 D41, E6a — 임시값, E-eval2b 뒤 조정): 그 시각 켜짐 분 중 '이어 봄(continued)' 비율이 이 이상이면
# 빈 시간에 평소 채널 먼저, 취향 방송은 평소 채널 방송보다 점수가 LEFT_ON_TASTE_MARGIN 이상 높을 때만
LEFT_ON_HOUR_SHARE = 0.5
LEFT_ON_TASTE_MARGIN = 0.2

# ②-4 긴 빈 시간('높음') 채우는 순서 · 이미 시작한 방송
FILL_ORDER = (
    "series",
    "cast",
    "genre",
    "habit",
)  # 다른 회차 → 좋아하는 출연자 → 좋아하는 장르 → 시간대 습관 (그다음 LG → 채널 유지)
FILL_HABIT_MIN = 0.5  # 시간대 습관으로 채우려면 그 시각 습관 점수가 이 이상
JOIN_MIN_LEFT_MIN = 15  # 이미 시작한 방송은 남은 시간이 15분 이상이고
JOIN_MIN_LEFT_RATIO = 0.5  # 전체 길이의 절반 이상일 때만 넣음

# '다음에'로 빠진 칸 자리 대신 채우기 (결정 D66): 빠진 칸 시간과 겹치는 방송 1편에 한해 하루 상한(S3)을 이 분까지 넘겨도 넣음.
# 0 이면 끔 (예전처럼 상한 엄수)
REPLACE_OVER_CAP_MIN = 30

# 기준표 S5. 새로 추천 1칸: 가장 좋아하는 장르와 가까운 장르 중, 시청 기록에서 이 비율 미만인 장르
NOVELTY_MAX_SEEN_SHARE = 0.05
# 새로 추천 LG 1개는 S9 취향 점수 기준에서 예외 (안 본 장르라 점수가 낮을 수밖에 없음). LG 비율 상한은 그대로. False 면 예외 없음
NOVELTY_LG_SKIPS_SCORE_RULE = True
NEAR_GENRES = {  # 가까운 장르 (예시 표. 바꿔도 됨)
    "뉴스": ["시사", "교양"],
    "시사": ["뉴스", "다큐"],
    "드라마": ["사극", "영화"],
    "사극": ["드라마", "다큐"],
    "예능": ["트로트", "요리"],
    "트로트": ["교양", "다큐", "예능"],
    "교양": ["다큐", "건강", "요리"],
    "다큐": ["교양", "시사"],
    "건강": ["교양", "요리"],
    "요리": ["교양", "건강"],
    "스포츠": ["취미", "다큐"],
    "영화": ["드라마", "다큐"],
    "취미": ["교양", "스포츠"],
}

# 기준표 S6. 켜짐 '높음' 구간이 처음 시작되면 이 시간(분) 안에 칸
FIRST_SLOT_WITHIN_MIN = 30

# 어색한 칸 막기 (D94, 12/2 사용자 결정): 팀 수집 편성표(216채널)에서 기준표는 통과하는데 눈에 어색한 칸
# 이보다 짧은 방송은 방송 칸으로 안 고름 ('챙겨 줘'·시간대 요청은 예외). 1~5분짜리가 칸이 되면 하루 채널 전환이 수십 번.
# 값은 SHORT_GAP_MIN(20분 미만 빈 시간은 채널 그대로)과 맞춤. 공통 샘플의 가장 짧은 방송이 20분
MIN_SLOT_MIN = 20
# 기본 후보에서 빼는 채널 (지우는 게 아니라 숨김): 외국어 채널 + 학습 채널. 채널 ID 기준 (팀 수집본은 ID = 채널 이름).
# 그 채널을 직접 골라 보신 기록이 있거나 그 채널 방송을 '챙겨 줘'로 넣으면 그분에게는 다시 나옴.
# ⚠ 채널 표에 '언어' 칸이 없어 이름 목록으로 둠. 수집 쪽에서 채널 속성이 오면 그걸로 바꿀 것
HIDDEN_CHANNELS: frozenset[str] = frozenset(
    {
        # 외국어
        "CNN International",
        "CNN US",
        "BBC News",
        "CNBC",
        "블룸버그",
        "CGTN",
        "CCTV4",
        "NHK World-JAPAN",
        "NHK World Premium",
        "TV5몽드",
        "아리랑TV",
        # 학습 (초·중·고 강의, 영어 교육, 대학 강의)
        "EBS English",
        "EBS+1",
        "EBS+2",
        "방송대학TV",
    }
)

# ZONE 제안 (Z1, D58) — ⚠ 근거 데이터 없음, E-eval 도구로 나중에 조정
ZONE_SUGGEST_DAYS = 14  # 최근 며칠 기록을 볼지
ZONE_SUGGEST_MIN_DAYS = 3  # 그 주제를 직접 골라 본 날 수
ZONE_SUGGEST_MIN_MINUTES = 120  # 그 주제 직접 고른 시청 합 (분)
ZONE_REJECT_DAYS = 14  # 제안을 거절하면 며칠 동안 같은 주제를 다시 제안 안 함 (⚠ 근거 데이터 없음, 나중 조정)

# 카테고리 기본 ZONE (결정 D67, 11/29 사용자): 모두에게 같은 카테고리 목록. 안 내용은 그분 취향 점수로, 목록 순서는
# special = 그 ZONE 방송에 붙이는 정보 종류 (D85, agents/zone_special.py): place 여행지 · dish 요리 이름 · artist 가수 · sport 종목.
# ask = 그 정보를 묻는 말 (방송에 정보가 있으면 답하고 없으면 "방송 정보에 없어요"). deep = 데이터가 아예 없는 것 (항상 모름).
# ZONE 하나 = 한 줄. 줄을 더하면 그 ZONE 의 편성·운영과 추가 기능 AI 가 같은 구조로 붙음 (D84, engine/agents). deep·deep_name 은 선택.
# 오늘 편성 칸 평균 점수 순. 주제는 ZoneTopic 과 같은 합집합 (장르 또는 제목 키워드). 기본 장르가 아님 (순서·내용은 사람마다 다름)
CATEGORY_ZONES = (
    # genres 는 대표 장르 또는 세부 태그 (실제 편성표 epg_snapshot/classify.py 가 붙임, D68).
    # keywords 는 태그 없는 데이터용 보조. 실제 제목에서 엉뚱하게 걸린 것(개그콘서트·건강한가요·비디오 여행·노래요리사·어린이동물티비) 빼고 좁힘
    {
        "key": "music",
        "name": "음악",
        "genres": ("트로트", "가요", "클래식", "오페라", "국악"),
        "keywords": ("노래", "클래식", "오페라", "국악"),
        "deep": ("가사", "무슨 노래", "노래 제목", "곡 제목", "누가 부른", "부른 사람"),
        "deep_name": "노래 제목·가사",
        "special": "artist",
        "favorite": ("artist", "genre"),
        "card": ("collection", "좋아하는 가수 방송 모아 보기"),
    },
    {
        "key": "travel",
        "name": "여행",
        "theme": "훌쩍 떠나고 싶은 오후",
        # 자연·동물은 뺌: 실제 편성표에선 대부분 외국어 자연 채널이라 여행 ZONE 이 그걸로 덮임 (12/8 실측). '새롭게' 이웃으로만 둠
        "facets": ("국내여행", "해외여행", "문화유산"),
        "genres": ("여행",),
        "keywords": ("기행", "한 바퀴"),
        "deep": ("가는 길", "가는 법", "맛집", "숙소", "얼마나 걸"),
        "deep_name": "가는 길·맛집",
        "special": "place",
        "card": ("map", "찜한 여행지 지도"),
        "ask": ("어디야", "어디예요", "어디냐", "어디지", "여행지", "어느 동네", "어느 나라"),
    },
    # 운동 = 따라 하는 체조·요가·걷기, 스포츠 = 경기 보기. 어르신에겐 다른 시간이라 나눔 (사용자 11/29)
    {
        "key": "exercise",
        "name": "운동",
        "genres": ("운동",),
        "keywords": ("체조", "운동", "걷기", "스트레칭"),
        "deep": ("동작", "자세", "어떻게 하", "몇 번씩", "따라 하"),
        "deep_name": "운동 동작",
    },
    {
        "key": "sports",
        "name": "스포츠 중계",
        "genres": ("스포츠", "야구", "축구", "농구", "배구"),
        "keywords": ("야구", "축구", "농구", "배구"),
        "deep": ("점수", "스코어", "이겼", "졌어", "순위", "몇 대 몇"),
        "deep_name": "경기 결과·순위",
        "special": "sport",
        "favorite": ("sport", "team"),
        "card": ("games", "좋아하는 팀 경기 일정"),
        "ask": ("무슨 종목", "무슨 경기", "어떤 종목", "무슨 운동"),
    },
    {
        "key": "cooking",
        "name": "요리",
        "theme": "오늘 뭐 먹지?",
        "facets": ("집밥", "맛집", "향토음식"),
        "genres": ("요리",),
        "keywords": ("밥상", "집밥"),
        "deep": ("레시피", "재료", "만드는 법", "어떻게 만들", "양념", "조리"),
        "deep_name": "레시피·재료",
        "special": "dish",
        "general": "recipe",  # 이 ZONE 만: 방송 정보에 없는 레시피를 LLM 이 '일반 요리법'으로 답함 (D86)
        "card": ("recipe", "요리법 물어보기"),
        "ask": ("무슨 요리", "어떤 요리", "뭐 만들", "뭘 만들", "요리 이름", "메뉴"),
    },
    {"key": "nature", "name": "자연·동물", "genres": ("자연·동물",), "keywords": ("자연", "동물 ")},
    # 추억 = 편성표에 표시가 없는 주제. 장르·제목 낱말로는 못 가려서 프로그램 이름 목록(zone_tags.json)으로만 채움 (D97)
    {
        "key": "memory",
        "name": "추억",
        "theme": "그 시절 우리가 사랑한 방송",
        "facets": ("옛드라마", "옛가요", "옛이야기"),
        "genres": (),
        "keywords": (),
    },
)

# ── 감성 ZONE · 취향 갈림길 (D97, 12/7 팀 수정 기획안 · 12/8 사용자) ──
# CATEGORY_ZONES 한 줄의 theme = 화면에 보일 감성 이름 (name 은 그대로 둠: 음성 이동·기존 화면이 씀),
# facets = 그 ZONE 을 이루는 세부 주제. 세부 주제는 방송마다 engine/zone_tags.py 가 붙임.
# 세부 주제 한 줄: say = 어르신께 보일 말, wider = '새롭게'로 권할 이웃 주제 (앞에서부터, 오늘 방송이 있는 첫 번째).
# 이웃은 다른 ZONE 의 주제여도 됨 (여행 → 시장·고장의 맛). 지어내지 않음: 오늘 틀 수 있는 방송이 없으면 그 카드는 안 냄.
ZONE_FACETS: dict[str, dict] = {
    "집밥": {"say": "집밥 요리법", "wider": ("맛집", "향토음식")},
    "맛집": {"say": "맛집 나들이", "wider": ("향토음식", "시장", "국내여행")},
    "향토음식": {"say": "고장의 맛", "wider": ("시장", "국내여행", "맛집")},
    "시장": {"say": "시장 이야기", "wider": ("향토음식", "국내여행")},
    "국내여행": {"say": "우리나라 여행", "wider": ("시장", "향토음식", "문화유산")},
    "해외여행": {"say": "세계 여행", "wider": ("국내여행", "향토음식", "자연·동물")},
    "자연·동물": {"say": "자연과 동물", "wider": ("국내여행", "해외여행")},
    "문화유산": {"say": "문화유산 이야기", "wider": ("국내여행", "옛이야기")},
    "옛드라마": {"say": "그 시절 드라마", "wider": ("옛가요", "옛이야기")},
    "옛가요": {"say": "그 시절 노래", "wider": ("옛드라마", "옛이야기")},
    "옛이야기": {"say": "그 시절 이야기", "wider": ("옛가요", "옛드라마", "문화유산")},
}
ZONE_FORK_MIN_ITEMS = (
    2  # 갈림길 카드는 오늘 틀 수 있는 방송이 이만큼은 있어야 냄 (1편짜리로 '더 깊게'라 하기 어려움)
)
ZONE_FORK_EXAMPLES = 3  # 카드에 보여 줄 방송 제목 수
ZONE_FORK_REST_DAYS = 1  # 한 번 답하면(그대로 보기 포함) 이 날 수 동안은 먼저 띄우지 말라고 알림 (⚠ 임시값)
ZONE_SIGNAL_DAYS = 7  # 고른 방향이 ZONE 편성을 미는 기간. 날마다 약해져서 이 날 수가 지나면 사라짐 (⚠ 임시값)
# 고른 날의 가산점 (취향 점수는 0~1 대). 좋아하는 팀·가수(10)보다는 약함.
# 더 깊게 = 겹치면 고른 주제가 이김 / 새롭게 = 빈 시간에 들어가고, 겹칠 땐 취향 점수가 비슷할 때만 이김 (원래 ZONE 방송을 덜 밀어냄)
ZONE_SIGNAL_BOOST = {"deeper": 1.0, "wider": 0.5}  # ⚠ 임시값
ZONE_SIGNAL_KEEP = 20  # 어르신 한 분의 선택 기록을 몇 개까지 남길지

# ZONE 만들기·관리 (D82, 사용자 11/30) — ⚠ 숫자는 임시값
ZONE_MAX_CUSTOM = 12  # 어르신 한 분이 만들 수 있는 ZONE 수 (목록을 열 때마다 ZONE 마다 편성을 짜서 상한을 둠)
ZONE_CHIP_MAX = 12  # 만들기 화면 칩: 장르·출연자 각각 몇 개까지
ZONE_EXPLORE_MAX = 6  # 탐색 화면: 추가할 만한 ZONE 몇 개까지
ZONE_EXPLORE_MIN_ITEMS = 2  # 탐색 후보는 오늘 칸이 이만큼은 있어야 권함 (1칸짜리는 ZONE 이라 하기 어려움)
ZONE_LOOKAHEAD_DAYS = 7  # 오늘 못 채울 때 '다음에 방송하는 날'을 며칠 뒤까지 찾을지
ZONE_PREVIEW_ITEMS = 3  # 미리 보기에 보여 줄 칸 수

# ── 음성 명령·기억 (D74, 설계/음성_기억_설계.md) ──
VOICE_CONFIRM_BELOW = 0.6  # 음성 인식 신뢰도가 이보다 낮으면 실행 전에 되묻기 (임시값, 실측 후 조정)
SWITCH_NOTICE_MIN = 1  # TV 가 1분마다 부름 → 칸 시작 1분 전부터 전환 안내를 돌려줌 (D79)
SWITCH_BANNER_SEC = 10  # 상단 글자 띠 10초 (11/30 기획 최종 방향). 띠 동안 "싫어" 면 취소
SWITCH_CONFIRM_SEC = (
    30  # 보낸 뒤 이 초 동안 실제 채널 확인이 없으면 unknown (D90, 임시값 — 실제 셋톱 응답 시간을 재면 바꿈)
)
SWITCH_LATE_MIN = 5  # 칸 시작 뒤 이 분 안이면 아직 물음 (늦게 켠 경우)
MEMO_MAX_READ = 50  # 답할 때 통째로 읽는 메모 수 (검색 없음)
MEMO_KEEP_DAYS = 90  # 고정 안 한 메모는 마지막으로 말한 뒤 90일이면 지움
TURN_KEEP_DAYS = 30  # 대화 원문 보관
MEMO_PROPOSE_WINDOW_DAYS = 7  # 관심사 장르 제안: 이 기간 안에
MEMO_PROPOSE_MIN_MENTIONS = 2  # 이만큼 말하면 제안
MEMO_BREAK_MIN = 30  # 식사·약 시간 → 고정 비움 길이(분) 제안

# AI 시청 도우미 · 소리 설정 (D82, 전부 임시값)
ASSISTANT_DEFAULT_LEVEL = "low"  # 처음엔 '물을 때만' (피그마 17 기본 표시)
ASSISTANT_QUESTIONS_MAX = 3  # 추천 질문 개수 (피그마 17 이 3개)
ASSISTANT_RELATED_MAX = 2  # 답에 붙이는 관련 방송
ASSISTANT_CAST_MAX = 4  # 한 번에 읽어 줄 출연자 수
ASSISTANT_CONTEXT_ITEMS = 5  # LLM 에 주는 '이따 편성' 줄 수 (토큰 아끼기)
ASSISTANT_ANSWER_MAX = 200  # LLM 답 길이 상한 (넘으면 버림)
SOUND_CLARITY_MAX = 2  # 말소리 또렷하게 0·1·2
SOUND_VOLUME_STEP = 2  # "소리 키워 줘" 한 번에 음량 칸

# ── ZONE별 AI (D84) — 총괄(하루표 엔진 + 음성 실행 그래프) 하나 + ZONE 마다 도우미 하나 ──
# 구조는 engine/agents/__init__.py. ZONE 하나 = 위 CATEGORY_ZONES 한 줄 (새 ZONE 은 거기 한 줄만 더하면 됨).
# 그 줄의 deep = 그 ZONE 에서 '더 깊게' 묻는 말, deep_name = 그 말로 찾는 것. 지금 편성표엔 방송 내용(줄거리·레시피)이 없어
# "아직 없어요 + 찜해 둘까요" 로 답하고 LLM 에는 안 보냄 (지어낼 위험 + 토큰). deep 을 안 적으면 아래 기본 말.
ZONE_AGENT_DEFAULT = {
    "deep": ("줄거리", "무슨 내용", "어떤 내용", "자세히"),
    "deep_name": "방송 내용",
}  # 그 밖의 기본·만든 ZONE
ZONE_AGENT_PICKS = 3  # 카드에 권하는 방송 수 (한 번에 메시지 적게)
ZONE_AGENT_CONTEXT_ITEMS = 5  # LLM 에 주는 ZONE 방송 줄 수 (토큰 아끼기)
ZONE_FOCUS_MIN_MINUTES = 30  # ZONE 안 '가장 오래 본 것'을 말하려면 이만큼은 봤어야 함 (⚠ 임시값)
ZONE_SAVE_RECENT_MIN = 10  # "방금 알려 준 거 저장" = 이 시간 안의 답 (분)
# ZONE 추천: 집마다 '즐겨 보는 ZONE' = 최근 ZONE_NEIGHBOR_DAYS 일 시청 분 상위 TOP 개 (MIN_MINUTES 이상).
# 기준 ZONE 을 즐겨 보는 다른 집이 MIN_HOUSEHOLDS 미만이면 추천을 만들지 않음 — 몇 집으로 %를 말하지 않고, 한 집이 드러나지 않게.
ZONE_NEIGHBOR_DAYS = 28
ZONE_NEIGHBOR_TOP = 2
ZONE_NEIGHBOR_MIN_MINUTES = 60
ZONE_NEIGHBOR_MIN_HOUSEHOLDS = 20  # ⚠ 임시값 (실제 가입 규모를 보고 정함)
ZONE_NEIGHBOR_MIN_SHARE = 0.3  # 이 비율 미만이면 '같이 본다'고 안 함
ZONE_NEIGHBOR_MAX = 2
ZONE_NEIGHBOR_DEMO_N = 120  # demo=true 가상 가구 수 (sim.make_population, 항상 같은 사람들)

# ── ZONE 특화 기능 (D85, 11/30 회의) ──
# 시연에 보일 기본 ZONE (회의 결정: 여행·요리·음악·스포츠 + 12/7 수정안의 추억). None 이면 전부. 숨긴 ZONE 은 지운 게 아니라 목록·이동에서만 빠짐.
ZONE_DEMO_ONLY: tuple[str, ...] | None = ("travel", "cooking", "memory", "music", "sports")
# 샘플 DB 에 시연용 방송(팀 경기 중계·가수별 방송)을 덧붙임. 실제 편성표 스냅샷을 쓸 때는 안 넣음
ZONE_DEMO_EXTRAS = True
# ZONE 이동 순서 (채널 ▲▼처럼 매번 같게). recommend = 추천(종합 하루표). 여기 없는 ZONE 은 뒤에 붙음
ZONE_NAV_ORDER = ("recommend", "cooking", "travel", "memory", "music", "sports")
ZONE_FAVORITE_BOOST = 10.0  # 좋아하는 종목·팀·가수 방송이 그 ZONE 편성에서 겹치면 이기게 (점수는 0~1 대)
ZONE_FAVORITE_MAX = 5  # 정할 수 있는 수
ZONE_FAVORITE_UPCOMING = 5  # 다음 경기·방송 줄 수
ZONE_FAVORITE_SUGGEST = 4  # 화면에 내놓을 고르기 후보 수 (고르는 부담 줄이기)
# 특별한 대회 (사용자 12/1): 평소 스포츠 ZONE 은 좋아하는 종목·팀의 경기·하이라이트·LG 채널로 채우고,
# 생중계는 이런 대회가 있을 때만 끼워 넣는다. 편성표 제목에 이 말이 있고 생방송 표시가 있을 때만 (지어내지 않음)
BIG_EVENT_WORDS = ("월드컵", "올림픽", "아시안게임", "WBC", "국가대표", "국대", "A매치", "평가전")
# ZONE 편성에서 특별한 대회 생중계에 얹는 점수. 취향 점수(0~1)에 더해져 평소 선호가 그대로 반영됨:
# 그 종목을 잘 보는 분은 확실히 들어가고, 전혀 안 보는 분은 아주 좋아하는 다른 방송과 겹치면 밀림
ZONE_EVENT_BOOST = 0.5
ZONE_FAVORITE_OPTIONS = 30  # 고를 수 있는 보기 수
RECIPE_MAX_ITEMS, RECIPE_MAX_LINE = 8, 80  # 일반 요리법: 재료·순서 줄 수와 한 줄 길이 상한
# My Point 고급 AI 기능 (D99, 12/8 사용자): CATEGORY_ZONES key → (종류, 버튼 이름). 없는 ZONE 은 404
ZONE_PREMIUM = {
    "cooking": ("recipe", "AI 레시피 정리"),
    "travel": ("trip", "AI 여행 플래너"),
    "memory": ("collection", "AI 최애 모음"),
}
TRIP_MAX_DAYS, TRIP_MAX_STOPS, TRIP_MAX_PREPARE, TRIP_MAX_LINE = 2, 4, 5, 60  # 일반 여행 안내 상한
PREMIUM_RELATED = 3  # 같이 보여 줄 오늘 방송 수
PREMIUM_COLLECTION_DAYS = 60  # 최애 모음: 최근 며칠 시청 기록
PREMIUM_COLLECTION_SHOWS, PREMIUM_COLLECTION_CAST = 5, 3
# 고급 기능 이용권 (D102, 화면 12). 결제·광고는 가짜 어댑터(premium_pass.FakeBilling) — 금액·광고 편수는 사업 확정 전이라 안 정함
PASS_OPTIONS = {
    "ad": ("광고 보고 무료로 이용", "보상형 광고를 본 뒤 1회 무료 이용권 받기", "광고 참여 시"),
    "buy": ("1회 이용권 구매", "필요할 때 한 번만 고급 기능 이용", "금액 별도 안내"),
    "subscribe": ("ZONE+ 구독", "여러 고급 기능을 편리하게 반복 이용", "구독 조건 별도 안내"),
}
ZONE_PLUS_DAYS = 30  # 구독 한 번 = 며칠 (임시값)
PASS_LOG_KEEP = 50  # 이용권 기록 몇 줄까지 남김

ZONE_INTEREST_MAX = 3  # 카드의 '관심' 줄 수 (가수·장르·종목·여행지)
# 제목 속 말 → 종목 (편성표에 종목 칸이 없어 제목·세부 장르로만 앎). 긴 말 먼저 볼 필요 없는 것만
SPORT_WORDS = {
    "야구": "야구", "메이저리그": "야구", "KBO": "야구",
    "축구": "축구", "K리그": "축구", "프리미어리그": "축구",
    "농구": "농구", "바스켓볼": "농구", "KBL": "농구",
    "배구": "배구", "V-리그": "배구",
    "당구": "당구", "PBA": "당구",
    "골프": "골프", "탁구": "탁구", "배드민턴": "배드민턴", "육상": "육상", "레슬링": "레슬링",
    "쇼트트랙": "쇼트트랙", "봅슬레이": "봅슬레이", "테니스": "테니스", "씨름": "씨름",
}  # fmt: skip

# ── ZONE 이 어제 본 것을 따라가기 (D104, engine/zone_recent.py). ZONE 편성 순위에만 씀, 하루표 점수는 그대로 ──
ZONE_RECENT_DAYS = 3  # 그날 전 며칠을 '최근'으로 보나
ZONE_RECENT_BASE_DAYS = 21  # 평소 비율 = 그 앞 ~ 21일 전 (최근 기간 뺌). 새로 보기 시작한 것만 밀려고 뺌
ZONE_RECENT_DECAY = 0.6  # 하루 지날 때마다 곱함 (어제 1.0, 그제 0.6, 사흘 전 0.36)
ZONE_RECENT_CAP_MIN = 30  # 한 편 무게는 머문 시간, 30분에서 멈춤 (D89 와 같음)
ZONE_RECENT_FULL_MIN = (
    90  # 최근 ZONE 기록이 이만큼(30분짜리 세 편) 돼야 가산점을 다 줌, 적으면 비례해서 줄임 (⚠ 임시값)
)
ZONE_RECENT_MIN_MIN = (
    30  # 그 ZONE 기록(무게 합)이 이보다 적으면 안 씀 — 어쩌다 한 편으로 흔들리지 않게 (⚠ 임시값)
)
ZONE_RECENT_BOOST = (
    0.5  # 늘어난 비율 1.0 일 때 가산점 (방송 점수는 0~1 대) (⚠ 임시값, 12/8 zone_eval 로 맞춤)
)

# ── 두 취향을 합친 ZONE (D105, engine/zone_mix.py, 12/8 사용자 "두 취향이 합쳐진 zone 엔진까지") ──
# 합칠 수 있는 기본 ZONE 짝 → 이름. 이름은 AI 초안(사람 확인 전), 화면에서 바꿀 수 있음. 스포츠·운동·자연은 시연에서 숨겨 뺌
MIX_PAIRS = {
    ("cooking", "travel"): "맛 따라 떠나는 ZONE",
    ("music", "travel"): "노래 따라 떠나는 ZONE",
    ("cooking", "memory"): "추억의 밥상 ZONE",
    ("memory", "travel"): "추억 따라 떠나는 ZONE",
    ("cooking", "music"): "밥상과 노래 ZONE",
    # 음악+추억은 안 합침: 옛가요가 두 ZONE 에 다 들어 합쳐도 거의 같은 편성 (12/8 실측), 시연에선 음악이 추억 안으로 감
}
# 조합할 수 있는 기본 ZONE = 시연 ZONE 3개 (12/8 사용자 확정: 먹지·떠나·추억, 음악은 추억 안으로).
# 음악을 넣으면 옛가요를 본 분이 '추억' 대신 '음악' 조합으로 가서 빼 둠. 스포츠·운동·자연도 시연에서 숨겨 뺌
MIX_KEYS = ("cooking", "memory", "travel")  # 조합할 수 있는 기본 ZONE (스포츠·운동·자연은 시연에서 숨겨 뺌)
MIX_NEVER = (("memory", "music"),)  # 같이 안 묶는 것: 옛가요가 두 ZONE 에 다 들어 합쳐도 거의 같은 편성
# 취향 점수 무게 (D106, 사용자 12/8 "장르·자주 본 방송·요청하고 오래 머문 방송을 조합") (⚠ 임시값)
MIX_W_CHOSEN = 1.5  # 직접 골라(요청해) 본 방송
MIX_W_LONG = 1.3  # 30분 이상 머물렀거나 끝까지 본 방송
MIX_W_FREQ = 1.3  # 같은 프로그램을 MIX_FREQ_DAYS 일 이상 본 '자주 본 방송'
MIX_FREQ_DAYS = 3
MIX_MIN_MINUTES = (
    120  # 최근 ZONE_SUGGEST_DAYS 일 동안 두 쪽 각각 이만큼은 봤어야 (머문 시간, 한 편 30분까지) (⚠ 임시값)
)
MIX_MIN_DAYS = 3  # 두 쪽 각각 본 날 수 (⚠ 임시값)
MIX_MIN_ITEMS = 3  # 오늘 합친 편성이 이보다 적으면 제안 안 함 (콘텐츠 부족)
MIX_BRIDGE_BOOST = 0.3  # 두 주제에 다 드는 방송(예: 향토음식 기행)을 합친 ZONE 에서 먼저 (⚠ 임시값)
MIX_SIDE_MIN = 0.3  # 합친 편성 분에서 한쪽이 이보다 적으면 그쪽 방송을 끌어올림 (둘 다 보이게) (⚠ 임시값)
MIX_SIDE_LIFT = 0.15  # 한 번에 올리는 가산점
MIX_SIDE_STEPS = 5  # 최대 몇 번 올려 보나 (그래도 모자라면 그 주제 방송이 오늘 적은 것)
