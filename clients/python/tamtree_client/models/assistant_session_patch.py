from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.assistant_session_patch_status_type_0 import AssistantSessionPatchStatusType0
from ..types import UNSET, Unset

T = TypeVar("T", bound="AssistantSessionPatch")


@_attrs_define
class AssistantSessionPatch:
    """
    Attributes:
        status (Union[AssistantSessionPatchStatusType0, None, Unset]):
        title (Union[None, Unset, str]):
    """

    status: Union[AssistantSessionPatchStatusType0, None, Unset] = UNSET
    title: Union[None, Unset, str] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        status: Union[None, Unset, str]
        if isinstance(self.status, Unset):
            status = UNSET
        elif isinstance(self.status, AssistantSessionPatchStatusType0):
            status = self.status.value
        else:
            status = self.status

        title: Union[None, Unset, str]
        if isinstance(self.title, Unset):
            title = UNSET
        else:
            title = self.title

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({})
        if status is not UNSET:
            field_dict["status"] = status
        if title is not UNSET:
            field_dict["title"] = title

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)

        def _parse_status(data: object) -> Union[AssistantSessionPatchStatusType0, None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                status_type_0 = AssistantSessionPatchStatusType0(data)

                return status_type_0
            except:  # noqa: E722
                pass
            return cast(Union[AssistantSessionPatchStatusType0, None, Unset], data)

        status = _parse_status(d.pop("status", UNSET))

        def _parse_title(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        title = _parse_title(d.pop("title", UNSET))

        assistant_session_patch = cls(
            status=status,
            title=title,
        )

        assistant_session_patch.additional_properties = d
        return assistant_session_patch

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
