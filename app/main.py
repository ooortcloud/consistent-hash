"""안정 해시 시뮬레이터 FastAPI 엔트리포인트 모듈.

각 학습 탭(step1 ~ step4)이 독립된 기본값과 클러스터 상태를 유지하도록
워크스페이스별 ClusterManager를 관리하며, 정적 UI와 REST API를 제공한다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.schemas import (
    AddNodeRequest,
    BulkKeyRequest,
    CompareModuloRequest,
    PutKeyRequest,
    ResetClusterRequest,
    VNodeBenchmarkRequest,
)
from core.cluster import ClusterManager, run_vnode_tradeoff_benchmark

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

# 1. FastAPI 앱 생성 및 각 탭(실습실) 목적에 맞는 독립 초기 클러스터 구성
app = FastAPI(title="Consistent Hash Interactive Lab", version="2.0.0")


def _create_initial_workspaces() -> dict[str, ClusterManager]:
    """각 학습 단계 목적에 최적화된 기본 클러스터 워크스페이스를 생성한다."""
    # 1. Step 1 (균등 분포): VNode=10으로 초기 편중 상태를 먼저 관찰하도록 구성
    ws_step1 = ClusterManager(node_count=4, vnodes=10)
    ws_step1.bulk_put(1000, prefix="item")

    # 2. Step 2 (키 라우팅): VNode=3(총 12개)으로 링 위 개별 가상 노드 라벨이 선명히 보이게 구성
    ws_step2 = ClusterManager(node_count=4, vnodes=3)

    # 3. Step 3 (스케일 증감): VNode=150 + 키 1,000개로 ~1/N 부분 이관과 Modulo 비교에 최적화
    ws_step3 = ClusterManager(node_count=4, vnodes=150)
    ws_step3.bulk_put(1000, prefix="item")

    # 4. Step 4 (핫스팟 완화): VNode=50 기반 클린 링 구성
    ws_step4 = ClusterManager(node_count=4, vnodes=50)

    # 5. 기본(default) 워크스페이스
    ws_default = ClusterManager(node_count=4, vnodes=150)
    ws_default.bulk_put(400, prefix="item")

    return {
        "default": ws_default,
        "step1": ws_step1,
        "step2": ws_step2,
        "step3": ws_step3,
        "step4": ws_step4,
    }


workspaces: dict[str, ClusterManager] = _create_initial_workspaces()


def _get_cluster(workspace: str) -> ClusterManager:
    """워크스페이스 이름에 해당하는 ClusterManager를 조회하거나 새로 생성한다."""
    if workspace not in workspaces:
        workspaces[workspace] = ClusterManager(node_count=4, vnodes=150)
    return workspaces[workspace]


# 2. 정적 파일 디렉토리 마운트
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_dashboard() -> FileResponse:
    """루트 경로 접속 시 웹 시뮬레이터 HTML 페이지를 반환한다."""
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/state")
def get_cluster_state(workspace: str = Query(default="default")) -> dict[str, Any]:
    """지정한 워크스페이스의 해시 링, 노드 분포, 이관 이력 스냅샷을 반환한다."""
    return _get_cluster(workspace).get_state_snapshot()


@app.post("/api/reset")
def reset_cluster(
    payload: ResetClusterRequest,
    workspace: str = Query(default="default"),
) -> dict[str, Any]:
    """지정한 워크스페이스를 새 노드 수와 가상 노드 수로 재초기화한다."""
    # 1. 새 클러스터 생성 및 초기 키 적재
    manager = ClusterManager(node_count=payload.node_count, vnodes=payload.vnodes)
    if payload.initial_keys > 0:
        manager.bulk_put(payload.initial_keys, prefix="item")

    # 2. 워크스페이스 교체 후 스냅샷 반환
    workspaces[workspace] = manager
    return manager.get_state_snapshot()


@app.post("/api/nodes")
def add_node(
    payload: AddNodeRequest,
    workspace: str = Query(default="default"),
) -> dict[str, Any]:
    """새 물리 노드를 추가하고 신규 노드가 점유한 링 구간 및 이관 결과를 반환한다."""
    # 1. 노드 추가 및 부분 이관 실행
    manager = _get_cluster(workspace)
    try:
        migration = manager.add_node(payload.node_id, vnodes=payload.vnodes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 2. 추가된 노드가 새로 차지한 반시계 방향 인접 구간 좌표 포함 반환
    state = manager.get_state_snapshot()
    state["last_migration"] = migration.__dict__
    state["highlight_intervals"] = manager.ring.get_node_intervals(payload.node_id.strip())
    return state


@app.delete("/api/nodes/{node_id}")
def remove_node(
    node_id: str,
    workspace: str = Query(default="default"),
) -> dict[str, Any]:
    """사용자가 선택한 물리 노드를 제거하고 해당 노드의 키만 다음 노드로 이관한다."""
    # 1. 제거 전 해당 노드가 담당하던 링 구간 스냅샷 확보
    manager = _get_cluster(workspace)
    vacated_intervals = manager.ring.get_node_intervals(node_id)

    # 2. 노드 제거 및 이관 실행
    try:
        migration = manager.remove_node(node_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    # 3. 갱신된 상태와 비워진 구간 좌표 함께 반환
    state = manager.get_state_snapshot()
    state["last_migration"] = migration.__dict__
    state["highlight_intervals"] = vacated_intervals
    return state


@app.post("/api/keys/bulk")
def bulk_insert_keys(
    payload: BulkKeyRequest,
    workspace: str = Query(default="default"),
) -> dict[str, Any]:
    """지정된 수만큼 테스트 키를 일괄 적재한다."""
    # 1. 대량 키 적재 실행
    manager = _get_cluster(workspace)
    try:
        result = manager.bulk_put(payload.count, prefix=payload.prefix)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 2. 최신 상태 스냅샷과 함께 반환
    state = manager.get_state_snapshot()
    state["bulk_result"] = result
    return state


@app.post("/api/keys")
def put_single_key(
    payload: PutKeyRequest,
    workspace: str = Query(default="default"),
) -> dict[str, Any]:
    """단일 키 저장 또는 핫스팟 키 솔팅 분산 저장을 수행하고 전체 샤드 목록을 반환한다."""
    # 1. 키 저장 및 전체 샤드 매핑 계산
    manager = _get_cluster(workspace)
    try:
        put_result = manager.put_key(
            key=payload.key,
            value=payload.value,
            salt_splits=payload.salt_splits,
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 2. 상태 스냅샷 및 전체 샤드 목록 반환
    state = manager.get_state_snapshot()
    state["put_result"] = put_result
    state["trace"] = manager.get_key(payload.key, shard_index=0)
    return state


@app.get("/api/keys/{key}")
def get_single_key(
    key: str,
    shard_index: int | None = Query(default=None, ge=0),
    workspace: str = Query(default="default"),
) -> dict[str, Any]:
    """단일 키의 저장 값과 해시 링 위 시계 방향 탐색 경로를 조회한다."""
    # 1. 링 조회 및 값 반환
    manager = _get_cluster(workspace)
    try:
        return manager.get_key(key=key, shard_index=shard_index)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/compare-modulo")
def compare_modulo(
    payload: CompareModuloRequest,
    workspace: str = Query(default="default"),
) -> dict[str, Any]:
    """현재 클러스터 기준으로 모듈로 해싱과 안정 해시의 키 재배치율 및 절감 자원을 비교한다."""
    # 1. 비교 시뮬레이션 실행
    manager = _get_cluster(workspace)
    try:
        return manager.compare_with_modulo(action=payload.action, target_node=payload.target_node)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/benchmark/vnodes")
def benchmark_vnodes(payload: VNodeBenchmarkRequest) -> dict[str, Any]:
    """웹 UI에서 가상 노드 수(1~500)별 균등성·메모리·속도 트레이드오프를 실시간 측정한다."""
    # 1. 실시간 트레이드오프 측정 수행
    rows = run_vnode_tradeoff_benchmark(
        node_count=payload.node_count,
        key_count=payload.key_count,
    )
    return {
        "node_count": payload.node_count,
        "key_count": payload.key_count,
        "rows": rows,
    }