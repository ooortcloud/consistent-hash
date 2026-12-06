"""인메모리 스토리지 클러스터, 데이터 이관 및 웹 벤치마크 모듈.

ConsistentHashRing을 기반으로 실제 Key-Value 데이터를 보유한 물리 노드를 관리하며,
노드 추가/제거 시 영향받는 범위의 키만 실제로 이관(Migration)한다.
또한 선택 노드 삭제를 반영한 모듈로 해싱 대비 자원 절감량 측정,
가상 노드 트레이드오프 실시간 벤치마크, 경량 핫스팟 키 솔팅 기능을 제공한다.
"""

from __future__ import annotations

import random
import statistics
import time
import tracemalloc
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from core.hash_ring import HASH_SPACE, ConsistentHashRing, hash32

# 시각화 시 노드 구분을 위한 기본 색상 팔레트
NODE_PALETTE: tuple[str, ...] = (
    "#3b82f6",
    "#10b981",
    "#f59e0b",
    "#ef4444",
    "#8b5cf6",
    "#ec4899",
    "#06b6d4",
    "#84cc16",
    "#f97316",
    "#6366f1",
)


@dataclass
class StorageNode:
    """실제 인메모리 Key-Value 데이터를 보관하는 논리적 물리 노드.

    Attributes:
        node_id: 노드 고유 ID.
        vnodes: 해당 노드에 할당된 가상 노드 수.
        color: 대시보드 시각화용 HEX 색상 코드.
        data: 노드가 현재 담당하여 보관 중인 키-값 딕셔너리.
    """

    node_id: str
    vnodes: int
    color: str
    data: dict[str, str] = field(default_factory=dict)


@dataclass
class MigrationRecord:
    """클러스터 토폴로지 변경으로 발생한 키 이관 이벤트 기록.

    Attributes:
        timestamp: 이벤트 발생 시각 (UTC HH:MM:SS).
        action: 변경 유형 ('add_node' 또는 'remove_node').
        target_node: 추가되거나 제거된 노드 ID.
        total_keys_before: 변경 직전 클러스터 전체 키 수.
        moved_keys: 실제 다른 노드로 이동한 키 수.
        dropped_keys: 마지막 노드 삭제로 유실(폐기)된 키 수.
        rebalance_percent: 전체 키 대비 이동한 키 비율 (%).
        flows: 노드 간 이동량 요약.
    """

    timestamp: str
    action: str
    target_node: str
    total_keys_before: int
    moved_keys: int
    dropped_keys: int
    rebalance_percent: float
    flows: dict[str, int]


def classify_distribution_status(cv_percent: float) -> dict[str, str]:
    """변동계수(CV)에 따른 서버 부하 영향 진단 문구와 심각도를 반환한다.

    Args:
        cv_percent: 클러스터 노드별 키 분포의 변동계수(%).

    Returns:
        level('good'|'ok'|'warn'|'danger'), title, description을 담은 딕셔너리.
    """
    # 1. CV 구간별 서버 부하 상태 분류
    if cv_percent < 5.0:
        return {
            "level": "good",
            "title": "안정 상태",
            "description": "모든 서버에 데이터와 요청이 고르게 분산된 이상적 상태",
        }
    if cv_percent < 15.0:
        return {
            "level": "ok",
            "title": "양호 상태",
            "description": "약간의 편차는 있으나 일반적인 서비스 운영에 무리가 없는 상태",
        }
    if cv_percent < 30.0:
        return {
            "level": "warn",
            "title": "편중 주의",
            "description": "일부 서버에 데이터와 트래픽이 치우치기 시작하는 상태",
        }
    return {
        "level": "danger",
        "title": "심각한 편중",
        "description": "특정 서버에 부하가 심각하게 편중될 수 있는 상태 (가상 노드 증설 필요)",
    }


def run_vnode_tradeoff_benchmark(
    node_count: int = 4,
    key_count: int = 5000,
    vnode_candidates: list[int] | None = None,
) -> list[dict[str, Any]]:
    """가상 노드 수 후보군별로 분포 편차, 링 메모리, 평균 조회 속도를 측정한다.

    Args:
        node_count: 실험에 사용할 물리 노드 수.
        key_count: 분포 및 조회 성능 측정용 키 개수.
        vnode_candidates: 비교할 가상 노드 개수 리스트.

    Returns:
        각 가상 노드 설정별 측정 지표 리스트.
    """
    # 1. 기본 후보군 및 공통 테스트 키셋 준비
    candidates = vnode_candidates or [1, 10, 50, 150, 500]
    keys = [f"bench:{idx}" for idx in range(key_count)]
    results: list[dict[str, Any]] = []

    # 2. 각 가상 노드 수별로 링 생성, 메모리, 키 분포, 조회 시간 측정
    for vnodes in candidates:
        metrics = _measure_single_vnode_setting(node_count, vnodes, keys)
        results.append(metrics)

    return results


def _measure_single_vnode_setting(
    node_count: int,
    vnodes: int,
    keys: list[str],
) -> dict[str, Any]:
    """단일 가상 노드 설정에 대한 링 메모리, 분포 편차, 평균 조회 시간을 측정한다."""
    # 1. tracemalloc을 이용해 순수 링 자료구조 메모리 증가량 측정
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    mem_before, _ = tracemalloc.get_traced_memory()

    ring = ConsistentHashRing(default_vnodes=vnodes)
    for idx in range(1, node_count + 1):
        ring.add_node(f"node-{idx}")

    mem_after, _ = tracemalloc.get_traced_memory()
    if not was_tracing:
        tracemalloc.stop()

    # 2. 키 라우팅 및 조회 지연시간 측정
    counts = {f"node-{idx}": 0 for idx in range(1, node_count + 1)}
    start_ns = time.perf_counter_ns()
    for key in keys:
        owner = ring.get_node(key)
        if owner is not None:
            counts[owner] += 1
    elapsed_ns = time.perf_counter_ns() - start_ns

    # 3. 분포 통계 및 서버 상태 문구 산출
    values = list(counts.values())
    mean_val = sum(values) / len(values)
    stdev_val = statistics.pstdev(values)
    cv_percent = round((stdev_val / mean_val) * 100.0, 2) if mean_val > 0 else 0.0
    status = classify_distribution_status(cv_percent)

    return {
        "vnodes": vnodes,
        "total_entries": len(ring),
        "min_keys": min(values),
        "max_keys": max(values),
        "stdev_keys": round(stdev_val, 1),
        "cv_percent": cv_percent,
        "status_level": status["level"],
        "status_title": status["title"],
        "memory_kb": round(max(0, mem_after - mem_before) / 1024.0, 2),
        "avg_lookup_us": round((elapsed_ns / len(keys)) / 1000.0, 3),
    }


class ClusterManager:
    """안정 해시 기반 분산 스토리지 클러스터 시뮬레이터."""

    def __init__(self, node_count: int = 4, vnodes: int = 150) -> None:
        """초기 노드를 구성하여 클러스터를 생성한다.

        Args:
            node_count: 초기 생성할 물리 노드 개수.
            vnodes: 물리 노드당 기본 가상 노드 수.

        Raises:
            ValueError: node_count가 0 미만이거나 vnodes가 1 미만인 경우.
        """
        # 1. 입력 파라미터 검증
        if node_count < 0:
            raise ValueError("node_count must be non-negative.")

        # 2. 해시 링 및 클러스터 상태 초기화
        self.default_vnodes: int = vnodes
        self.ring: ConsistentHashRing = ConsistentHashRing(default_vnodes=vnodes)
        self.nodes: dict[str, StorageNode] = {}
        self.hot_keys: dict[str, int] = {}
        self.migrations: list[MigrationRecord] = []
        self._color_seq: int = 0
        self._bulk_seq: int = 0

        # 3. 초기 노드 배치
        for idx in range(1, node_count + 1):
            self.add_node(f"node-{idx}", vnodes=vnodes)

    def _next_color(self) -> str:
        """노드에 배정할 다음 시각화 색상을 순환 선택한다."""
        color = NODE_PALETTE[self._color_seq % len(NODE_PALETTE)]
        self._color_seq += 1
        return color

    def _collect_all_items(self) -> list[tuple[str, str, str]]:
        """클러스터 내 모든 노드에 저장된 (소유 노드 ID, 키, 값) 목록을 수집한다."""
        items: list[tuple[str, str, str]] = []
        for node_id, node in self.nodes.items():
            for key, value in node.data.items():
                items.append((node_id, key, value))
        return items

    def _record_migration(
        self,
        action: str,
        target_node: str,
        total_keys_before: int,
        moved_keys: int,
        dropped_keys: int,
        flows: dict[str, int],
    ) -> MigrationRecord:
        """이관 통계를 계산해 이력 리스트 선두에 저장한다."""
        # 1. 전체 키 대비 재배치 비율(%) 산출
        ratio = (moved_keys / total_keys_before * 100.0) if total_keys_before > 0 else 0.0

        # 2. 기록 생성 및 최근 30건 유지
        record = MigrationRecord(
            timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S"),
            action=action,
            target_node=target_node,
            total_keys_before=total_keys_before,
            moved_keys=moved_keys,
            dropped_keys=dropped_keys,
            rebalance_percent=round(ratio, 2),
            flows=flows,
        )
        self.migrations.insert(0, record)
        if len(self.migrations) > 30:
            self.migrations.pop()
        return record

    def add_node(self, node_id: str, vnodes: int | None = None) -> MigrationRecord:
        """클러스터에 새 물리 노드를 추가하고 영향받는 구간의 키만 이관한다.

        Args:
            node_id: 추가할 노드 ID.
            vnodes: 해당 노드에 할당할 가상 노드 수.

        Returns:
            실제 이동된 키 통계가 담긴 MigrationRecord.
        """
        # 1. 추가 전 전체 키 스냅샷 확보 및 신규 노드 링 등록
        cleaned_id = node_id.strip()
        target_vnodes = self.default_vnodes if vnodes is None else vnodes
        existing_items = self._collect_all_items()
        total_before = len(existing_items)

        self.ring.add_node(cleaned_id, vnodes=target_vnodes)
        self.nodes[cleaned_id] = StorageNode(
            node_id=cleaned_id,
            vnodes=target_vnodes,
            color=self._next_color(),
        )

        # 2. 새 링 기준으로 소유권이 신규 노드로 바뀐 키만 추출해 실제 이동
        moved_keys = 0
        flows: dict[str, int] = {}
        for old_owner, key, value in existing_items:
            new_owner = self.ring.get_node(key)
            if new_owner is not None and new_owner != old_owner:
                self.nodes[old_owner].data.pop(key)
                self.nodes[new_owner].data[key] = value
                moved_keys += 1
                flow_label = f"{old_owner} -> {new_owner}"
                flows[flow_label] = flows.get(flow_label, 0) + 1

        # 3. 이관 이력 기록 및 반환
        return self._record_migration(
            action="add_node",
            target_node=cleaned_id,
            total_keys_before=total_before,
            moved_keys=moved_keys,
            dropped_keys=0,
            flows=flows,
        )

    def remove_node(self, node_id: str) -> MigrationRecord:
        """클러스터에서 사용자가 선택한 물리 노드를 제거하고 해당 노드의 키만 이관한다.

        Args:
            node_id: 제거할 물리 노드 ID.

        Returns:
            이관 통계가 담긴 MigrationRecord.

        Raises:
            KeyError: 존재하지 않는 노드를 제거하려는 경우.
        """
        # 1. 제거 전 전체 키 개수 계산 및 대상 노드 분리
        if node_id not in self.nodes:
            raise KeyError(f"Node '{node_id}' does not exist in the cluster.")

        total_before = sum(len(node.data) for node in self.nodes.values())
        removed_node = self.nodes.pop(node_id)
        self.ring.remove_node(node_id)

        # 2. 제거된 노드가 보유하던 키만 다음 시계 방향 노드로 이관
        moved_keys = 0
        dropped_keys = 0
        flows: dict[str, int] = {}

        if self.nodes:
            for key, value in removed_node.data.items():
                target_owner = self.ring.get_node(key)
                if target_owner is not None:
                    self.nodes[target_owner].data[key] = value
                    moved_keys += 1
                    flow_label = f"{node_id} -> {target_owner}"
                    flows[flow_label] = flows.get(flow_label, 0) + 1
        else:
            dropped_keys = len(removed_node.data)

        # 3. 이관 이력 기록 및 반환
        return self._record_migration(
            action="remove_node",
            target_node=node_id,
            total_keys_before=total_before,
            moved_keys=moved_keys,
            dropped_keys=dropped_keys,
            flows=flows,
        )

    def put_key(self, key: str, value: str, salt_splits: int = 1) -> dict[str, Any]:
        """키-값을 저장하며, salt_splits > 1인 경우 핫스팟 완화를 위해 여러 샤드로 분산 저장한다.

        Args:
            key: 저장할 원본 키.
            value: 저장할 값.
            salt_splits: 1이면 단일 저장, 2 이상이면 key#0 ~ key#(k-1)로 분산 저장.

        Returns:
            모든 샤드의 좌표, 안착 가상 노드, 물리 노드 정보를 담은 결과 딕셔너리.
        """
        # 1. 클러스터 상태 및 입력 유효성 검증
        if not self.nodes:
            raise RuntimeError("Cluster has no active nodes.")
        cleaned_key = key.strip()
        if not cleaned_key:
            raise ValueError("key must not be empty.")
        if salt_splits < 1:
            raise ValueError("salt_splits must be at least 1.")

        # 2. 일반 키 vs 핫스팟 솔팅 키에 대해 전체 샤드 매핑 생성 및 저장
        shards: list[dict[str, Any]] = []
        if salt_splits == 1:
            self.hot_keys.pop(cleaned_key, None)
            lookup = self.ring.locate(cleaned_key)
            assert lookup is not None
            self.nodes[lookup.node_id].data[cleaned_key] = value
            shards.append(self._build_shard_entry(cleaned_key, lookup))
        else:
            self.hot_keys[cleaned_key] = salt_splits
            for idx in range(salt_splits):
                shard_key = f"{cleaned_key}#{idx}"
                lookup = self.ring.locate(shard_key)
                assert lookup is not None
                self.nodes[lookup.node_id].data[shard_key] = value
                shards.append(self._build_shard_entry(shard_key, lookup))

        # 3. 노드별 샤드 집중 횟수 집계 및 전체 샤드 목록 반환
        node_hit_counts: dict[str, int] = {}
        for shard in shards:
            nid = shard["node_id"]
            node_hit_counts[nid] = node_hit_counts.get(nid, 0) + 1

        return {
            "key": cleaned_key,
            "salt_splits": salt_splits,
            "unique_nodes": sorted(node_hit_counts.keys()),
            "node_hit_counts": node_hit_counts,
            "shards": shards,
        }

    def _build_shard_entry(self, shard_key: str, lookup: Any) -> dict[str, Any]:
        """샤드 1건의 링 좌표, 각도, 가상 노드, 물리 노드 정보를 직렬화한다."""
        return {
            "shard_key": shard_key,
            "key_pos": lookup.key_pos,
            "vnode_pos": lookup.vnode_pos,
            "vnode_label": lookup.vnode_label,
            "node_id": lookup.node_id,
            "key_angle_deg": round((lookup.key_pos / HASH_SPACE) * 360.0, 2),
            "vnode_angle_deg": round((lookup.vnode_pos / HASH_SPACE) * 360.0, 2),
        }

    def get_key(self, key: str, shard_index: int | None = None) -> dict[str, Any]:
        """키를 조회하고 해시 링 위 탐색 경로 및 전체 샤드 목록을 함께 반환한다.

        Args:
            key: 조회할 원본 키.
            shard_index: 핫스팟 키 조회 시 특정 샤드 번호를 지정하고 싶을 때 사용.

        Returns:
            조회된 값, 대표 경로 추적 정보, 전체 샤드 매핑 목록을 담은 딕셔너리.
        """
        # 1. 클러스터 및 입력 검증
        if not self.nodes:
            raise RuntimeError("Cluster has no active nodes.")
        cleaned_key = key.strip()

        # 2. 핫스팟 키 여부에 따라 조회 대상 샤드 결정
        is_salted = cleaned_key in self.hot_keys
        if is_salted:
            splits = self.hot_keys[cleaned_key]
            chosen_idx = (shard_index % splits) if shard_index is not None else random.randrange(splits)
            effective_key = f"{cleaned_key}#{chosen_idx}"
        else:
            effective_key = cleaned_key

        # 3. 링 위치 조회 및 저장 값 추출
        lookup = self.ring.locate(effective_key)
        assert lookup is not None
        stored_value = self.nodes[lookup.node_id].data.get(effective_key)

        return {
            "key": cleaned_key,
            "effective_key": effective_key,
            "found": stored_value is not None,
            "value": stored_value,
            "is_salted": is_salted,
            "salt_splits": self.hot_keys.get(cleaned_key, 1),
            "key_pos": lookup.key_pos,
            "vnode_pos": lookup.vnode_pos,
            "vnode_label": lookup.vnode_label,
            "node_id": lookup.node_id,
            "key_angle_deg": round((lookup.key_pos / HASH_SPACE) * 360.0, 2),
            "vnode_angle_deg": round((lookup.vnode_pos / HASH_SPACE) * 360.0, 2),
            "wrapped_around": lookup.key_pos > lookup.vnode_pos,
        }

    def bulk_put(self, count: int, prefix: str = "item") -> dict[str, Any]:
        """지정한 개수만큼 테스트 키를 일괄 생성하여 클러스터에 적재한다."""
        # 1. 클러스터 상태 및 개수 검증
        if not self.nodes:
            raise RuntimeError("Cluster has no active nodes.")
        if count < 1:
            raise ValueError("count must be at least 1.")

        # 2. 중복 없는 순번으로 키를 생성하여 해시 링 기반으로 분산 적재
        start_seq = self._bulk_seq
        for offset in range(count):
            key = f"{prefix}:{start_seq + offset}"
            lookup = self.ring.locate(key)
            assert lookup is not None
            self.nodes[lookup.node_id].data[key] = f"val-{start_seq + offset}"

        self._bulk_seq += count
        total_keys = sum(len(node.data) for node in self.nodes.values())
        return {"inserted": count, "total_keys": total_keys}

    def _simulate_modulo_rebalance(
        self,
        keys: list[str],
        before_nodes: list[str],
        after_nodes: list[str],
    ) -> dict[str, Any]:
        """동일 키셋에 대해 전통적 모듈로 해싱(hash % N) 시 이동하는 키 비율을 계산한다."""
        # 1. 변경 전/후 나머지 연산으로 배정된 노드 비교
        moved = 0
        before_len = len(before_nodes)
        after_len = len(after_nodes)

        for key in keys:
            key_hash = hash32(key)
            owner_before = before_nodes[key_hash % before_len]
            owner_after = after_nodes[key_hash % after_len]
            if owner_before != owner_after:
                moved += 1

        # 2. 비율 산출 후 반환
        ratio = (moved / len(keys) * 100.0) if keys else 0.0
        return {"moved_keys": moved, "rebalance_percent": round(ratio, 2)}

    def _simulate_consistent_rebalance(
        self,
        keys: list[str],
        before_nodes: list[str],
        action: str,
        victim_node: str | None = None,
    ) -> dict[str, Any]:
        """동일 키셋과 현재 가상 노드 설정으로 안정 해시 시뮬레이션 시 이동 비율을 계산한다."""
        # 1. 시뮬레이션 전용 해시 링 구성 및 변경 전 소유 노드 기록
        sim_ring = ConsistentHashRing(default_vnodes=self.default_vnodes)
        for node_id in before_nodes:
            sim_ring.add_node(node_id, vnodes=self.nodes[node_id].vnodes)

        before_owners = [sim_ring.get_node(key) for key in keys]

        # 2. 토폴로지 변경 적용 (노드 추가 또는 선택 노드 제거)
        if action == "add":
            sim_ring.add_node("__sim_new_node__", vnodes=self.default_vnodes)
        else:
            assert victim_node is not None
            sim_ring.remove_node(victim_node)

        # 3. 변경 후 소유 노드가 달라진 키 개수 집계
        moved = 0
        for key, owner_before in zip(keys, before_owners):
            if sim_ring.get_node(key) != owner_before:
                moved += 1

        ratio = (moved / len(keys) * 100.0) if keys else 0.0
        return {"moved_keys": moved, "rebalance_percent": round(ratio, 2)}

    def compare_with_modulo(
        self,
        action: str = "add",
        target_node: str | None = None,
    ) -> dict[str, Any]:
        """현재 클러스터 기준으로 모듈로 해싱과 안정 해시의 키 재배치율 및 절감 자원을 비교한다.

        Args:
            action: 'add' (노드 추가) 또는 'remove' (선택 노드 제거).
            target_node: action이 'remove'일 때 제거할 특정 노드 ID. None이면 마지막 노드 선택.

        Returns:
            두 방식의 이동 키 수, 재배치율(%), 방어(Save)한 키 수, 절감 배수를 포함한 비교 리포트.
        """
        # 1. 비교 가능한 시나리오 조건 검증
        if action not in ("add", "remove"):
            raise ValueError("action must be 'add' or 'remove'.")

        node_ids = list(self.nodes.keys())
        if not node_ids:
            raise ValueError("At least 1 node is required.")
        if action == "remove" and len(node_ids) < 2:
            raise ValueError("At least 2 nodes are required to simulate node removal.")

        victim: str | None = None
        if action == "remove":
            victim = target_node if target_node is not None else node_ids[-1]
            if victim not in self.nodes:
                raise KeyError(f"Node '{victim}' does not exist in the cluster.")

        # 2. 현재 적재된 키를 우선 사용하고, 비어 있으면 1,000개 표본 키로 비교 수행
        keys = [key for _, key, _ in self._collect_all_items()]
        using_sample = False
        if not keys:
            keys = [f"sample:{idx}" for idx in range(1000)]
            using_sample = True

        # 3. 변경 후 노드 목록 확정 및 두 알고리즘 시뮬레이션 실행
        after_nodes = (
            node_ids + ["__sim_new_node__"]
            if action == "add"
            else [nid for nid in node_ids if nid != victim]
        )
        modulo_res = self._simulate_modulo_rebalance(keys, node_ids, after_nodes)
        consistent_res = self._simulate_consistent_rebalance(keys, node_ids, action, victim_node=victim)

        # 4. Modulo 대비 Save된 키 이동량 및 절감 비율 계산
        saved_keys = max(0, modulo_res["moved_keys"] - consistent_res["moved_keys"])
        saved_points = round(modulo_res["rebalance_percent"] - consistent_res["rebalance_percent"], 2)
        reduction_factor = (
            round(modulo_res["moved_keys"] / consistent_res["moved_keys"], 1)
            if consistent_res["moved_keys"] > 0
            else None
        )

        return {
            "action": action,
            "target_node": victim,
            "node_count_before": len(node_ids),
            "node_count_after": len(after_nodes),
            "total_keys": len(keys),
            "using_sample_keys": using_sample,
            "modulo": modulo_res,
            "consistent_hash": consistent_res,
            "saved_keys": saved_keys,
            "saved_percent_points": saved_points,
            "reduction_factor": reduction_factor,
        }

    def get_stats(self) -> dict[str, Any]:
        """클러스터 전체 키 분포 균등성 지표 및 서버 부하 영향 진단을 계산한다."""
        # 1. 노드별 보유 키 수 추출
        counts = [len(node.data) for node in self.nodes.values()]
        total_keys = sum(counts)

        # 2. 노드가 존재할 때 표준편차 및 변동계수 산출
        if counts:
            mean_keys = total_keys / len(counts)
            stdev_keys = statistics.pstdev(counts)
            cv_percent = round((stdev_keys / mean_keys * 100.0), 2) if mean_keys > 0 else 0.0
        else:
            mean_keys = 0.0
            stdev_keys = 0.0
            cv_percent = 0.0

        status = classify_distribution_status(cv_percent)

        return {
            "node_count": len(self.nodes),
            "default_vnodes": self.default_vnodes,
            "total_vnodes": len(self.ring),
            "total_keys": total_keys,
            "mean_keys_per_node": round(mean_keys, 2),
            "stdev_keys": round(stdev_keys, 2),
            "cv_percent": cv_percent,
            "status": status,
        }

    def get_state_snapshot(self) -> dict[str, Any]:
        """웹 대시보드 렌더링에 필요한 클러스터 전체 상태 스냅샷을 반환한다."""
        # 1. 클러스터 통계 계산
        stats = self.get_stats()
        total_keys = stats["total_keys"]

        # 2. 물리 노드별 요약 정보 구성
        node_summaries = []
        for node in self.nodes.values():
            key_count = len(node.data)
            share_percent = (key_count / total_keys * 100.0) if total_keys > 0 else 0.0
            node_summaries.append(
                {
                    "node_id": node.node_id,
                    "vnodes": node.vnodes,
                    "color": node.color,
                    "key_count": key_count,
                    "share_percent": round(share_percent, 2),
                }
            )

        # 3. 링 위 가상 노드 목록, 최근 이관 이력, 핫스팟 키 상태와 함께 반환
        return {
            "stats": stats,
            "nodes": node_summaries,
            "vnodes": self.ring.get_vnode_entries(),
            "migrations": [asdict(item) for item in self.migrations],
            "hot_keys": dict(self.hot_keys),
        }