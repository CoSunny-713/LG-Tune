"""공통 샘플을 개발용 DB(backend/.env 의 MYMODE_DB_PATH)에 새로 넣는다. 기존 내용은 지움.

실행: (backend 폴더에서) uv run python scripts/load_sample.py
- SQLite 파일(기본 data/mymode.db): 바로 지우고 새로 넣는다 (내 PC 파일이라 남에게 영향 없음)
- PostgreSQL 주소: 팀이 같이 쓰는 DB 일 수 있어서 `--reset` 을 붙여야만 지운다.
  (편성표·어르신·시청 기록·하루표가 전부 지워짐. 팀원이 넣은 실제 편성표도 포함)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.db import Base, close_engine, describe, init_db, is_url, make_engine, make_session_factory
from app.models.sample import load_sample
from app.settings import settings

target = settings.mymode_db_path
if is_url(target) and "--reset" not in sys.argv[1:]:
    sys.exit(
        f"{describe(target)} 는 서버 DB 예요. 여기 있는 표를 전부 지우고 샘플로 바꾸려면 --reset 을 붙여 주세요.\n"
        "  uv run python scripts/load_sample.py --reset\n"
        "(팀이 같이 쓰는 DB 라면 팀원이 넣은 편성표도 지워지니 먼저 물어보세요)"
    )
engine = make_engine(target)
Base.metadata.drop_all(engine)
init_db(engine)
with make_session_factory(engine)() as session:
    counts = load_sample(session)
close_engine(engine)
print(f"{describe(target)} 에 샘플을 넣었어요: {counts}")
