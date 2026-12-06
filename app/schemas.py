"""FastAPI 요청 바디 검증용 Pydantic 스키마 정의 모듈."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ResetClusterRequest(BaseModel):
    """클러스터 초기화 요청 모델."""

    node_count: int = Field(default=4, ge=1, le=12, description="초기 물리 노드 수 (1~12)")
    vnodes: int = Field(default=150, ge=1, le=500, description="노드당 가상 노드 수 (1~500)")
    initial_keys: int = Field(default=1000, ge=0, le=20000, description="초기 자동 적재 키 수")


class AddNodeRequest(BaseModel):
    """물리 노드 추가 요청 모델."""

    node_id: str = Field(..., min_length=1, max_length=40, description="새 노드 식별자")
    vnodes: int | None = Field(default=None, ge=1, le=500, description="선택적 가상 노드 수")


class BulkKeyRequest(BaseModel):
    """테스트 키 대량 적재 요청 모델."""

    count: int = Field(default=1000, ge=1, le=20000, description="생성할 키 수")
    prefix: str = Field(default="item", min_length=1, max_length=20, description="키 접두사")


class PutKeyRequest(BaseModel):
    """단일 키 저장 및 핫스팟 솔팅 설정 요청 모델."""

    key: str = Field(..., min_length=1, max_length=100, description="저장할 키")
    value: str = Field(default="payload", max_length=500, description="저장할 값")
    salt_splits: int = Field(default=1, ge=1, le=20, description="핫스팟 솔팅 분할 수 (1이면 일반 저장)")


class CompareModuloRequest(BaseModel):
    """모듈로 해싱 대비 재배치율 비교 요청 모델."""

    action: Literal["add", "remove"] = Field(default="add", description="비교 시나리오 유형")
    target_node: str | None = Field(default=None, description="제거 비교 시 대상 물리 노드 ID")


class VNodeBenchmarkRequest(BaseModel):
    """가상 노드 수별 트레이드오프 웹 벤치마크 요청 모델."""

    node_count: int = Field(default=4, ge=2, le=12, description="물리 노드 수")
    key_count: int = Field(default=5000, ge=500, le=20000, description="측정용 키 수")