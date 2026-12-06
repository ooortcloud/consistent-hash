"""안정 해시 링(Consistent Hash Ring) 코어 모듈.

이 모듈은 0 ~ 2^32 - 1 범위의 원형 해시 공간 위에서
물리 노드를 다수의 가상 노드(Virtual Node)로 분산 배치하고,
이진 탐색(bisect_left)을 통해 키의 담당 노드를 결정하는 자료구조를 제공한다.
"""

from __future__ import annotations

import bisect
import hashlib
from dataclasses import dataclass

# 32비트 원형 해시 공간 크기 (0 ~ 4,294,967,295)
HASH_SPACE: int = 2**32


def hash32(raw_key: str) -> int:
    """임의의 문자열을 SHA-256 기반 32비트 부호 없는 정수로 변환한다.

    Python 내장 hash()는 실행 시마다 시드가 바뀌므로,
    재현 가능한 매핑을 위해 결정적 해시 함수를 사용한다.

    Args:
        raw_key: 해싱할 원본 문자열 (키 또는 가상 노드 식별자).

    Returns:
        0 이상 2^32 미만 범위의 정수 해시 좌표.
    """
    # 1. UTF-8 인코딩 후 SHA-256 다이제스트 생성
    digest_hex = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    # 2. 상위 32비트(16진수 8자리)를 정수로 변환하여 링 좌표 반환
    return int(digest_hex[:8], 16)


@dataclass(frozen=True)
class RingLookupResult:
    """해시 링 키 조회 결과를 담는 불변 데이터 클래스.

    Attributes:
        key_pos: 조회 대상 키의 링 위 해시 좌표.
        vnode_pos: 시계 방향으로 매칭된 첫 번째 가상 노드의 해시 좌표.
        vnode_label: 매칭된 가상 노드의 식별 라벨.
        node_id: 매칭된 가상 노드가 소속된 물리 노드 ID.
    """

    key_pos: int
    vnode_pos: int
    vnode_label: str
    node_id: str


class ConsistentHashRing:
    """가상 노드 기반 안정 해시 링 구현 클래스.

    정렬된 좌표 배열(positions)과 좌표-노드 매핑(ring_map)을 유지하여
    빠른 시계 방향 조회와 동적 노드 추가/제거를 지원한다.
    """

    def __init__(self, default_vnodes: int = 150) -> None:
        """안정 해시 링을 초기화한다.

        Args:
            default_vnodes: 물리 노드당 생성할 기본 가상 노드 개수.

        Raises:
            ValueError: default_vnodes가 1 미만인 경우 발생.
        """
        # 1. 기본 가상 노드 수 유효성 검증
        if default_vnodes < 1:
            raise ValueError("default_vnodes must be at least 1.")

        # 2. 링 내부 자료구조 초기화
        self.default_vnodes: int = default_vnodes
        self.positions: list[int] = []
        self.ring_map: dict[int, str] = {}
        self.vnode_labels: dict[int, str] = {}
        self.node_vnodes: dict[str, list[int]] = {}

    def _allocate_unique_position(self, node_id: str, vnode_index: int) -> tuple[int, str]:
        """단일 가상 노드에 대해 충돌 없는 해시 좌표를 할당한다.

        Args:
            node_id: 대상 물리 노드 ID.
            vnode_index: 해당 물리 노드의 가상 노드 순번.

        Returns:
            (충돌 없는 해시 좌표, 최종 가상 노드 라벨) 튜플.
        """
        # 1. 기본 가상 노드 라벨로 초기 해시 좌표 계산
        attempt = 0
        candidate_label = f"{node_id}#{vnode_index}"
        pos = hash32(candidate_label)

        # 2. 이미 점유된 좌표일 경우 접미사를 증가시키며 재해싱
        while pos in self.ring_map:
            attempt += 1
            candidate_label = f"{node_id}#{vnode_index}#c{attempt}"
            pos = hash32(candidate_label)

        return pos, candidate_label

    def add_node(self, node_id: str, vnodes: int | None = None) -> list[int]:
        """해시 링에 새로운 물리 노드와 해당 가상 노드들을 추가한다.

        Args:
            node_id: 추가할 물리 노드의 고유 식별자.
            vnodes: 생성할 가상 노드 수. None이면 default_vnodes를 사용한다.

        Returns:
            새로 할당되어 링에 삽입된 가상 노드 좌표 리스트.

        Raises:
            ValueError: node_id가 비어 있거나 이미 존재하거나 vnodes가 1 미만인 경우.
        """
        # 1. 입력 파라미터 및 중복 노드 검증
        cleaned_id = node_id.strip()
        if not cleaned_id:
            raise ValueError("node_id must not be empty.")
        if cleaned_id in self.node_vnodes:
            raise ValueError(f"Node '{cleaned_id}' already exists in the ring.")

        target_vnodes = self.default_vnodes if vnodes is None else vnodes
        if target_vnodes < 1:
            raise ValueError("vnodes must be at least 1.")

        # 2. 가상 노드 수만큼 링 좌표를 할당하고 정렬 상태를 유지하며 삽입
        assigned_positions: list[int] = []
        for idx in range(target_vnodes):
            pos, label = self._allocate_unique_position(cleaned_id, idx)
            bisect.insort(self.positions, pos)
            self.ring_map[pos] = cleaned_id
            self.vnode_labels[pos] = label
            assigned_positions.append(pos)

        # 3. 물리 노드별 가상 노드 인덱스 등록
        self.node_vnodes[cleaned_id] = assigned_positions
        return assigned_positions

    def remove_node(self, node_id: str) -> list[int]:
        """해시 링에서 특정 물리 노드와 소속 가상 노드들을 제거한다.

        Args:
            node_id: 제거할 물리 노드의 식별자.

        Returns:
            제거된 가상 노드 좌표 리스트.

        Raises:
            KeyError: 링에 존재하지 않는 node_id를 제거하려는 경우.
        """
        # 1. 제거 대상 노드 존재 여부 확인
        if node_id not in self.node_vnodes:
            raise KeyError(f"Node '{node_id}' does not exist in the ring.")

        # 2. 매핑 테이블에서 해당 노드의 모든 가상 노드 정보 제거
        removed_positions = self.node_vnodes.pop(node_id)
        remove_set = set(removed_positions)
        for pos in removed_positions:
            self.ring_map.pop(pos, None)
            self.vnode_labels.pop(pos, None)

        # 3. 정렬된 좌표 배열을 순회 필터링으로 재구성
        self.positions = [pos for pos in self.positions if pos not in remove_set]
        return removed_positions

    def locate(self, key: str) -> RingLookupResult | None:
        """주어진 키가 링 위에서 매핑되는 위치와 담당 노드 상세 정보를 조회한다.

        Args:
            key: 라우팅할 데이터 키.

        Returns:
            매핑 상세 정보를 담은 RingLookupResult. 링이 비어 있으면 None.
        """
        # 1. 빈 링 여부 확인
        if not self.positions:
            return None

        # 2. 키 해싱 후 이진 탐색으로 시계 방향 첫 번째 가상 노드 인덱스 탐색
        key_pos = hash32(key)
        idx = bisect.bisect_left(self.positions, key_pos)

        # 3. 마지막 가상 노드를 지나쳤다면 링의 시작(0번 인덱스)으로 순환
        if idx == len(self.positions):
            idx = 0

        # 4. 최종 가상 노드 좌표 및 물리 노드 정보 반환
        vnode_pos = self.positions[idx]
        return RingLookupResult(
            key_pos=key_pos,
            vnode_pos=vnode_pos,
            vnode_label=self.vnode_labels[vnode_pos],
            node_id=self.ring_map[vnode_pos],
        )

    def get_node(self, key: str) -> str | None:
        """주어진 키를 담당하는 물리 노드 ID를 반환한다.

        Args:
            key: 조회할 키 문자열.

        Returns:
            담당 물리 노드 ID. 링이 비어 있으면 None.
        """
        # 1. 링 위치 조회 수행
        result = self.locate(key)

        # 2. 조회 결과가 존재할 때만 물리 노드 ID 반환
        return result.node_id if result is not None else None

    def get_node_intervals(self, node_id: str) -> list[dict[str, float | int]]:
        """특정 물리 노드가 현재 링 위에서 담당하는 반시계 방향 인접 구간 목록을 반환한다.

        시각화 시 노드 추가/제거로 인해 영향받는 구간만 색상 호(Arc)로 강조하는 데 사용된다.

        Args:
            node_id: 구간을 조회할 물리 노드 ID.

        Returns:
            구간별 시작/종료 좌표 및 각도 딕셔너리 리스트.
        """
        # 1. 빈 링이거나 미등록 노드인 경우 빈 목록 반환
        if not self.positions or node_id not in self.node_vnodes:
            return []

        # 2. 해당 노드 가상 노드들의 직전 좌표(반시계 방향)와 현재 좌표 쌍 수집
        intervals: list[dict[str, float | int]] = []
        total = len(self.positions)
        for idx, pos in enumerate(self.positions):
            if self.ring_map[pos] == node_id:
                prev_pos = self.positions[(idx - 1) % total]
                intervals.append(
                    {
                        "start_pos": prev_pos,
                        "end_pos": pos,
                        "start_angle_deg": round((prev_pos / HASH_SPACE) * 360.0, 2),
                        "end_angle_deg": round((pos / HASH_SPACE) * 360.0, 2),
                    }
                )
        return intervals

    def get_vnode_entries(self) -> list[dict[str, object]]:
        """시각화 및 진단을 위해 링 위의 모든 가상 노드 목록을 각도와 함께 반환한다.

        Returns:
            좌표 오름차순으로 정렬된 가상 노드 딕셔너리 리스트.
        """
        # 1. 정렬된 좌표를 순회하며 360도 각도로 변환한 엔트리 구성
        return [
            {
                "position": pos,
                "angle_deg": round((pos / HASH_SPACE) * 360.0, 2),
                "node_id": self.ring_map[pos],
                "label": self.vnode_labels[pos],
            }
            for pos in self.positions
        ]

    def __len__(self) -> int:
        """링에 등록된 전체 가상 노드 개수를 반환한다."""
        return len(self.positions)