import datetime
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field
from dateutil.parser import isoparse

from ..models.target_out_kind import TargetOutKind
from ..models.target_out_method import TargetOutMethod
from ..models.target_out_pacing import TargetOutPacing
from ..models.target_out_state import TargetOutState

if TYPE_CHECKING:
    from ..models.target_instructions import TargetInstructions


T = TypeVar("T", bound="TargetOut")


@_attrs_define
class TargetOut:
    """
    Attributes:
        created_at (datetime.datetime):
        failures (int):
        id (str):
        include_subdomains (bool):
        instructions (TargetInstructions): What the member puts in place to verify, worded for the method.
        intrusive (bool):
        kind (TargetOutKind):
        last_checked_at (Union[None, datetime.datetime]):
        last_error (Union[None, str]):
        method (TargetOutMethod):
        pacing (TargetOutPacing):
        state (TargetOutState):
        updated_at (datetime.datetime):
        value (str):
        verified_at (Union[None, datetime.datetime]):
    """

    created_at: datetime.datetime
    failures: int
    id: str
    include_subdomains: bool
    instructions: "TargetInstructions"
    intrusive: bool
    kind: TargetOutKind
    last_checked_at: Union[None, datetime.datetime]
    last_error: Union[None, str]
    method: TargetOutMethod
    pacing: TargetOutPacing
    state: TargetOutState
    updated_at: datetime.datetime
    value: str
    verified_at: Union[None, datetime.datetime]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        created_at = self.created_at.isoformat()

        failures = self.failures

        id = self.id

        include_subdomains = self.include_subdomains

        instructions = self.instructions.to_dict()

        intrusive = self.intrusive

        kind = self.kind.value

        last_checked_at: Union[None, str]
        if isinstance(self.last_checked_at, datetime.datetime):
            last_checked_at = self.last_checked_at.isoformat()
        else:
            last_checked_at = self.last_checked_at

        last_error: Union[None, str]
        last_error = self.last_error

        method = self.method.value

        pacing = self.pacing.value

        state = self.state.value

        updated_at = self.updated_at.isoformat()

        value = self.value

        verified_at: Union[None, str]
        if isinstance(self.verified_at, datetime.datetime):
            verified_at = self.verified_at.isoformat()
        else:
            verified_at = self.verified_at

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "created_at": created_at,
                "failures": failures,
                "id": id,
                "include_subdomains": include_subdomains,
                "instructions": instructions,
                "intrusive": intrusive,
                "kind": kind,
                "last_checked_at": last_checked_at,
                "last_error": last_error,
                "method": method,
                "pacing": pacing,
                "state": state,
                "updated_at": updated_at,
                "value": value,
                "verified_at": verified_at,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.target_instructions import TargetInstructions

        d = dict(src_dict)
        created_at = isoparse(d.pop("created_at"))

        failures = d.pop("failures")

        id = d.pop("id")

        include_subdomains = d.pop("include_subdomains")

        instructions = TargetInstructions.from_dict(d.pop("instructions"))

        intrusive = d.pop("intrusive")

        kind = TargetOutKind(d.pop("kind"))

        def _parse_last_checked_at(data: object) -> Union[None, datetime.datetime]:
            if data is None:
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                last_checked_at_type_0 = isoparse(data)

                return last_checked_at_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, datetime.datetime], data)

        last_checked_at = _parse_last_checked_at(d.pop("last_checked_at"))

        def _parse_last_error(data: object) -> Union[None, str]:
            if data is None:
                return data
            return cast(Union[None, str], data)

        last_error = _parse_last_error(d.pop("last_error"))

        method = TargetOutMethod(d.pop("method"))

        pacing = TargetOutPacing(d.pop("pacing"))

        state = TargetOutState(d.pop("state"))

        updated_at = isoparse(d.pop("updated_at"))

        value = d.pop("value")

        def _parse_verified_at(data: object) -> Union[None, datetime.datetime]:
            if data is None:
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                verified_at_type_0 = isoparse(data)

                return verified_at_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, datetime.datetime], data)

        verified_at = _parse_verified_at(d.pop("verified_at"))

        target_out = cls(
            created_at=created_at,
            failures=failures,
            id=id,
            include_subdomains=include_subdomains,
            instructions=instructions,
            intrusive=intrusive,
            kind=kind,
            last_checked_at=last_checked_at,
            last_error=last_error,
            method=method,
            pacing=pacing,
            state=state,
            updated_at=updated_at,
            value=value,
            verified_at=verified_at,
        )

        target_out.additional_properties = d
        return target_out

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
