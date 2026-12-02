"""기타 연동/확장 기능 (D84) — 구조도 맨 아래 칸. 새로 만든 게 아니라 이미 있는 기능의 목록이다.

총괄 메인 에이전트(음성 실행 그래프)가 전환·규칙·소리 말을 여기 기능으로 보낸다. 아직 없는 것은 planned 로 적는다 (있는 척하지 않음).
"""

from ...contracts.rest import ExtensionFeature


def features(senior_id: str) -> list[ExtensionFeature]:
    base = f"/api/schedules/{senior_id}"
    return [
        ExtensionFeature(
            key="easy_tv",
            name="Easy TV 기능 연동",
            status="planned",
            does="LG 이지 TV 화면·기능과의 연동. 아직 연결하지 않음 (채널 전환은 시연에서 시뮬레이션)",
        ),
        ExtensionFeature(
            key="voice_access",
            name="음성·접근성 기능",
            status="ready",
            does="말로 채널 전환·편성 변경(D79), 말소리 또렷하게·소리 조절(D82), 안내 음성(D75)",
            paths=["/api/commands", f"{base}/switch-prompt", f"{base}/sound", f"{base}/change-prompt"],
        ),
        ExtensionFeature(
            key="tv_convenience",
            name="기타 TV 편의 기능",
            status="ready",
            does="대화 기억(D74)·AI 시청 도우미 설정(D82)·찜(D84)",
            paths=[f"{base}/memos", f"{base}/assistant", f"{base}/saved"],
        ),
    ]
