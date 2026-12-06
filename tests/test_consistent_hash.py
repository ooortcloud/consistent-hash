"""안정 해시 링 및 클러스터 시뮬레이션 단위 테스트 모듈.

이진 탐색 경계(Wrap-around), 노드 추가/제거 시 부분 이관 불변식,
가상 노드에 따른 분포 균등성 개선, 핫스팟 키 솔팅, 선택 노드 제거 시 모듈로 비교를 검증한다.
"""

from __future__ import annotations

from core.cluster import ClusterManager
from core.hash_ring import ConsistentHashRing, hash32


def test_empty_ring_returns_none() -> None:
    """노드가 없는 빈 해시 링에서 조회 시 None을 반환해야 한다."""
    # 1. 빈 링 생성 및 조회
    ring = ConsistentHashRing(default_vnodes=10)

    # 2. 반환값 None 검증
    assert ring.get_node("any-key") is None
    assert ring.locate("any-key") is None


def test_deterministic_hashing_and_lookup() -> None:
    """동일 키는 항상 동일한 좌표와 동일한 물리 노드로 매핑되어야 한다."""
    # 1. 동일 구성을 가진 두 개의 링 생성
    ring_a = ConsistentHashRing(default_vnodes=50)
    ring_b = ConsistentHashRing(default_vnodes=50)
    for node_id in ("node-1", "node-2", "node-3"):
        ring_a.add_node(node_id)
        ring_b.add_node(node_id)

    # 2. 동일 키셋에 대한 매핑 일관성 검증
    for idx in range(100):
        key = f"session:{idx}"
        assert ring_a.get_node(key) == ring_b.get_node(key)


def test_clockwise_exact_hit_and_wrap_around() -> None:
    """키 좌표가 가상 노드와 같을 때 해당 노드로, 최대 좌표 초과 시 0번 인덱스로 순환해야 한다."""
    # 1. 수동으로 제어 가능한 vnodes=1 링 구성
    ring = ConsistentHashRing(default_vnodes=1)
    ring.add_node("node-a")
    ring.add_node("node-b")

    # 2. 0번 인덱스 노드와 정확히 일치하는 키 라벨로 경계 hit 검증
    first_pos = ring.positions[0]
    first_label = ring.vnode_labels[first_pos]
    exact_lookup = ring.locate(first_label)
    assert exact_lookup is not None
    assert exact_lookup.vnode_pos == first_pos
    assert ring.get_node(first_label) == ring.ring_map[first_pos]

    # 3. 최대 좌표보다 큰 가상 키를 구성해 0번 인덱스로 Wrap-around 됨을 검증
    max_pos = ring.positions[-1]
    candidate_key = None
    for idx in range(5000):
        trial = f"wrap-probe-{idx}"
        if hash32(trial) > max_pos:
            candidate_key = trial
            break

    assert candidate_key is not None
    lookup = ring.locate(candidate_key)
    assert lookup is not None
    assert lookup.vnode_pos == ring.positions[0]


def test_add_node_only_moves_keys_to_new_node() -> None:
    """노드 추가 시 기존 노드 간 불필요한 이동 없이 새 노드로만 키가 이관되어야 한다."""
    # 1. 3개 노드 클러스터에 1,500개 키 적재
    cluster = ClusterManager(node_count=3, vnodes=150)
    cluster.bulk_put(1500, prefix="user")
    before_mapping = {
        key: node_id for node_id, node in cluster.nodes.items() for key in node.data
    }

    # 2. 4번째 노드 추가 및 점유 구간 조회 검증
    record = cluster.add_node("node-4")
    intervals = cluster.ring.get_node_intervals("node-4")
    assert len(intervals) == 150

    # 3. 전체 키 보존 및 이동 방향 불변식 검증
    after_mapping = {
        key: node_id for node_id, node in cluster.nodes.items() for key in node.data
    }
    assert len(after_mapping) == 1500
    assert record.moved_keys > 0

    for key, old_owner in before_mapping.items():
        new_owner = after_mapping[key]
        if new_owner != old_owner:
            assert new_owner == "node-4"


def test_remove_selected_node_only_moves_its_keys() -> None:
    """사용자가 선택한 노드 제거 시 그 노드의 키만 이동하고 타 노드의 키는 유지되어야 한다."""
    # 1. 4개 노드 클러스터에 1,200개 키 적재
    cluster = ClusterManager(node_count=4, vnodes=150)
    cluster.bulk_put(1200, prefix="order")
    before_mapping = {
        key: node_id for node_id, node in cluster.nodes.items() for key in node.data
    }
    node2_key_count = len(cluster.nodes["node-2"].data)

    # 2. 중간 노드(node-2) 선택 제거
    record = cluster.remove_node("node-2")

    # 3. 제거된 노드의 키 수만큼만 이동했고, 타 노드 키는 제자리에 유지됨을 검증
    assert record.moved_keys == node2_key_count
    after_mapping = {
        key: node_id for node_id, node in cluster.nodes.items() for key in node.data
    }
    assert len(after_mapping) == 1200

    for key, old_owner in before_mapping.items():
        if old_owner != "node-2":
            assert after_mapping[key] == old_owner


def test_virtual_nodes_reduce_distribution_skew() -> None:
    """가상 노드 수를 늘리면 물리 노드당 키 개수 변동계수(CV)가 크게 감소해야 한다."""
    # 1. vnodes=1 클러스터 vs vnodes=150 클러스터에 동일 키셋 적재
    skewed_cluster = ClusterManager(node_count=5, vnodes=1)
    balanced_cluster = ClusterManager(node_count=5, vnodes=150)
    skewed_cluster.bulk_put(3000, prefix="item")
    balanced_cluster.bulk_put(3000, prefix="item")

    # 2. 변동계수(CV) 비교
    skewed_cv = skewed_cluster.get_stats()["cv_percent"]
    balanced_cv = balanced_cluster.get_stats()["cv_percent"]
    assert balanced_cv < skewed_cv
    assert balanced_cv < 15.0


def test_hotspot_key_salting_returns_all_shards() -> None:
    """핫스팟 키에 salt_splits를 지정하면 모든 샤드 매핑이 반환되고 여러 노드에 분산되어야 한다."""
    # 1. 4개 노드 클러스터에 단일 핫스팟 키를 8개 샤드로 분할 저장
    cluster = ClusterManager(node_count=4, vnodes=50)
    put_res = cluster.put_key("celebrity:1", "hot-payload", salt_splits=8)

    # 2. 모든 샤드 목록 반환 및 다중 물리 노드 분산 검증
    assert len(put_res["shards"]) == 8
    assert len(put_res["unique_nodes"]) >= 2

    # 3. 각 샤드별 정상 조회 검증
    for idx in range(8):
        get_res = cluster.get_key("celebrity:1", shard_index=idx)
        assert get_res["found"] is True
        assert get_res["value"] == "hot-payload"


def test_consistent_hash_saves_keys_over_modulo() -> None:
    """노드 추가 및 선택 노드 제거 시 안정 해시가 모듈로보다 훨씬 많은 키 이동을 방어해야 한다."""
    # 1. 5개 노드 클러스터에 2,000개 키 적재
    cluster = ClusterManager(node_count=5, vnodes=150)
    cluster.bulk_put(2000, prefix="doc")

    # 2. 노드 추가 및 특정 노드(node-2) 제거 시 자원 절감량 검증
    add_report = cluster.compare_with_modulo(action="add")
    remove_report = cluster.compare_with_modulo(action="remove", target_node="node-2")

    assert add_report["saved_keys"] > 0
    assert remove_report["saved_keys"] > 0
    assert add_report["consistent_hash"]["rebalance_percent"] < add_report["modulo"]["rebalance_percent"]
    assert remove_report["consistent_hash"]["rebalance_percent"] < remove_report["modulo"]["rebalance_percent"]