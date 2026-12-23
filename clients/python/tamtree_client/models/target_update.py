from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.target_update_pacing_type_0 import TargetUpdatePacingType0
from ..types import UNSET, Unset

T = TypeVar("T", bound="TargetUpdate")


@_attrs_define
class TargetUpdate:
    """
    Attributes:
        intrusive (Union[None, Unset, bool]):
        pacing (Union[None, TargetUpdatePacingType0, Unset]):
    """

    intrusive: Union[None, Unset, bool] = UNSET
    pacing: Union[None, TargetUpdatePacingType0, Unset] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        intrusive: Union[None, Unset, bool]
        if isinstance(self.intrusive, Unset):
            intrusive = UNSET
        else:
            intrusive = self.intrusive

        pacing: Union[None, Unset, str]
        if isinstance(self.pacing, Unset):
            pacing = UNSET
        elif isinstance(self.pacing, TargetUpdatePacingType0):
            pacing = self.pacing.value
        else:
            pacing = self.pacing

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({})
        if intrusive is not UNSET:
            field_dict["intrusive"] = intrusive
        if pacing is not UNSET:
            field_dict["pacing"] = pacing

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)

        def _parse_intrusive(data: object) -> Union[None, Unset, bool]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, bool], data)

        intrusive = _parse_intrusive(d.pop("intrusive", UNSET))

        def _parse_pacing(data: object) -> Union[None, TargetUpdatePacingType0, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                pacing_type_0 = TargetUpdatePacingType0(data)

                return pacing_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, TargetUpdatePacingType0, Unset], data)

        pacing = _parse_pacing(d.pop("pacing", UNSET))

        target_update = cls(
            intrusive=intrusive,
            pacing=pacing,
        )

        target_update.additional_properties = d
        return target_update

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
