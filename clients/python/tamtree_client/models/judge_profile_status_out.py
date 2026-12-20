from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="JudgeProfileStatusOut")


@_attrs_define
class JudgeProfileStatusOut:
    """The judge setting, and whether it can run. A judge that is set but
    cannot run (its profile deleted, or no key) is skipped on every check
    that needs it, so the Trust page warns instead of staying quiet.

        Attributes:
            profile_name (Union[None, str]):
            message (Union[None, Unset, str]):
            status (Union[Unset, str]):  Default: 'off'.
    """

    profile_name: Union[None, str]
    message: Union[None, Unset, str] = UNSET
    status: Union[Unset, str] = "off"
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        profile_name: Union[None, str]
        profile_name = self.profile_name

        message: Union[None, Unset, str]
        if isinstance(self.message, Unset):
            message = UNSET
        else:
            message = self.message

        status = self.status

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "profile_name": profile_name,
            }
        )
        if message is not UNSET:
            field_dict["message"] = message
        if status is not UNSET:
            field_dict["status"] = status

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)

        def _parse_profile_name(data: object) -> Union[None, str]:
            if data is None:
                return data
            return cast(Union[None, str], data)

        profile_name = _parse_profile_name(d.pop("profile_name"))

        def _parse_message(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        message = _parse_message(d.pop("message", UNSET))

        status = d.pop("status", UNSET)

        judge_profile_status_out = cls(
            profile_name=profile_name,
            message=message,
            status=status,
        )

        judge_profile_status_out.additional_properties = d
        return judge_profile_status_out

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
