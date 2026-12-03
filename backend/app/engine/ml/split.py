"""날짜 나누기 + 프로세스를 나눌 때(fork) 그대로 물려주는 큰 자료."""

TRAIN_DAYS = range(2, 9)  # 3~9일째 (0부터 셈)
VAL_DAY = 9  # 10일째: 학습을 언제 멈출지 정함
TEST_CUTOFF = 10  # 시험 특징은 10일째까지 기록만
TEST_DAYS = range(10, 14)  # 11~14일째 (통째로 숨김)

G: dict = {}  # world · personas · logs · seen · crowd · model
