"""도구(Tool) 실행에 필요한 공유 상태 및 콜백 저장소."""

# ── 공유 상태 (Supervisor의 poll_node가 매 사이클마다 갱신) ────────────────────
mig_registry: dict = {}
sql_registry: dict = {}
tuning_registry: dict = {}

# ── 실행 콜백 (에이전트 초기화 시 주입) ─────────────────────────────────────────
callbacks: dict = {}

def init_callbacks(**kwargs):
    """에이전트 인스턴스와 로거 등의 콜백을 등록합니다."""
    for key, val in kwargs.items():
        callbacks[key] = val

def get_registries():
    """레지스트리 참조를 반환합니다."""
    return mig_registry, sql_registry, tuning_registry
