from collections.abc import Mapping
from typing import Any, TypeVar, Union

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="FitCheckIn")


@_attrs_define
class FitCheckIn:
    """
    Attributes:
        distance_metric (Union[Unset, str]):  Default: 'cosine'.
        embed_profile (Union[Unset, str]):  Default: ''.
    """

    distance_metric: Union[Unset, str] = "cosine"
    embed_profile: Union[Unset, str] = ""
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        distance_metric = self.distance_metric

        embed_profile = self.embed_profile

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({})
        if distance_metric is not UNSET:
            field_dict["distance_metric"] = distance_metric
        if embed_profile is not UNSET:
            field_dict["embed_profile"] = embed_profile

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        distance_metric = d.pop("distance_metric", UNSET)

        embed_profile = d.pop("embed_profile", UNSET)

        fit_check_in = cls(
            distance_metric=distance_metric,
            embed_profile=embed_profile,
        )

        fit_check_in.additional_properties = d
        return fit_check_in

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
