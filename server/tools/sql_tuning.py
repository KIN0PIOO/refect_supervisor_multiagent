from langchain_core.tools import tool
from server.tools.context import tuning_registry, callbacks

@tool
def run_sql_tuning(row_ids: list) -> str:
    """SQL 튜닝 작업을 실행합니다. row_ids 목록으로 대상 작업들을 지정합니다."""
    results = []
    logger = callbacks.get("logger")
    
    for row_id in row_ids:
        job = tuning_registry.get(str(row_id))
        if job is None:
            results.append(f"row_id={row_id} 없음")
            continue
        try:
            callbacks["sql_inc"](row_id)
            callbacks["tune_proc"](job)
            results.append(f"row_id={row_id} 완료")
        except Exception as exc:
            if logger:
                logger.error(f"[SqlTuningTool] row_id={row_id} 오류: {exc}")
            results.append(f"row_id={row_id} 실패 — {exc}")
            
    return "SqlTuning 결과: " + " | ".join(results)
