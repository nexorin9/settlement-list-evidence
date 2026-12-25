"""五态机：待取证 → 取证中 → 待确认 → 已提交 / 已驳回。

合法迁移表写死在本模块，非法迁移抛 IllegalTransitionError 并记一条审计
（谁 actor、何时、从哪态到哪态、被拒原因）；状态推进带版本号校验
（expected_version），不匹配抛 ConcurrentUpdateError——报错而非覆盖。

已提交、已驳回为终态：已驳回是院内结论，原样记录不覆盖。
"""

from __future__ import annotations

from enum import Enum

from . import audit_chain
from .store import CaseStore


class CaseState(str, Enum):
    """五态枚举；value 即中文态名，直接落库。"""

    PENDING_EVIDENCE = "待取证"
    EVIDENCING = "取证中"
    PENDING_CONFIRMATION = "待确认"
    SUBMITTED = "已提交"
    REJECTED = "已驳回"

    @property
    def label(self) -> str:
        return self.value


# 合法迁移表：键 = 当前态，值 = 允许去到的态。终态对应空元组。
LEGAL_TRANSITIONS: dict[CaseState, tuple[CaseState, ...]] = {
    CaseState.PENDING_EVIDENCE: (CaseState.EVIDENCING,),
    CaseState.EVIDENCING: (
        CaseState.PENDING_CONFIRMATION,  # 结论通过出处强校验后
        CaseState.PENDING_EVIDENCE,      # 取证失败回退
    ),
    CaseState.PENDING_CONFIRMATION: (CaseState.SUBMITTED, CaseState.REJECTED),
    CaseState.SUBMITTED: (),
    CaseState.REJECTED: (),
}


class CaseNotFoundError(Exception):
    """病例未登记在台账库。"""


class IllegalTransitionError(Exception):
    """非法迁移：从 from_state 到 to_state 不在迁移表内。"""

    def __init__(
        self,
        from_state: CaseState,
        to_state: CaseState,
        reason: str,
    ) -> None:
        super().__init__(f"非法迁移 {from_state.value} → {to_state.value}：{reason}")
        self.from_state = from_state
        self.to_state = to_state
        self.reason = reason


class ConcurrentUpdateError(Exception):
    """并发推进冲突：expected_version 与库内版本不匹配，报错而非覆盖。"""

    def __init__(
        self,
        encounter_no: str,
        expected_version: int,
        actual_version: int,
    ) -> None:
        super().__init__(
            f"病例 {encounter_no} 版本冲突：期望 {expected_version}，"
            f"实际 {actual_version}，拒绝覆盖"
        )
        self.encounter_no = encounter_no
        self.expected_version = expected_version
        self.actual_version = actual_version


class StateMachine:
    """包一层 CaseStore 的迁移执行器；每次成功/被拒迁移都留审计痕。"""

    def __init__(self, store: CaseStore) -> None:
        self.store = store

    def transition(
        self,
        encounter_no: str,
        to_state: CaseState | str,
        actor: str,
        expected_version: int,
        reason: str = "",
    ) -> str:
        """推进一例的状态；返回推进后的新 state_version。

        to_state 可传 CaseState 或中文态名。非法迁移与版本冲突都会先记
        审计再抛错，保证「被拒」这件事本身也在链上。
        """
        target = CaseState(to_state) if not isinstance(to_state, CaseState) else to_state
        case = self.store.get_case(encounter_no)
        if case is None:
            raise CaseNotFoundError(f"病例 {encounter_no} 未登记，无法迁移状态")

        current = CaseState(case.state)
        if target not in LEGAL_TRANSITIONS[current]:
            why = reason or f"{current.value} 不允许迁移到 {target.value}"
            audit_chain.record_state_rejected(
                self.store,
                encounter_no,
                current.value,
                target.value,
                actor,
                why,
            )
            raise IllegalTransitionError(current, target, why)

        if expected_version != case.state_version:
            why = (
                f"并发推进：期望版本 {expected_version}，"
                f"库内版本 {case.state_version}，拒绝覆盖"
            )
            audit_chain.record_state_rejected(
                self.store,
                encounter_no,
                current.value,
                target.value,
                actor,
                why,
            )
            raise ConcurrentUpdateError(
                encounter_no, expected_version, case.state_version
            )

        bumped = self.store.bump_case_state(encounter_no, target.value, expected_version)
        if not bumped:
            # 读与写之间被别的进程抢先：CAS 失败，报并发错，不重试不覆盖。
            latest = self.store.get_case(encounter_no)
            raise ConcurrentUpdateError(
                encounter_no,
                expected_version,
                latest.state_version if latest else -1,
            )

        audit_chain.record_state_transition(
            self.store,
            encounter_no,
            current.value,
            target.value,
            actor,
            reason or "合法迁移",
            state_version=expected_version + 1,
        )
        return expected_version + 1


__all__ = [
    "LEGAL_TRANSITIONS",
    "CaseNotFoundError",
    "CaseState",
    "ConcurrentUpdateError",
    "IllegalTransitionError",
    "StateMachine",
]
