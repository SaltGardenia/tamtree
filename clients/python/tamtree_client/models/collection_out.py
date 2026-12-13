from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="CollectionOut")


@_attrs_define
class CollectionOut:
    """What an existing collection holds, for the attach form to map.

    Attributes:
        count (int):
        dim (int):
        fields (list[str]):
        metric (Union[None, str]):
        name (str):
        vectors (list[str]):
    """

    count: int
    dim: int
    fields: list[str]
    metric: Union[None, str]
    name: str
    vectors: list[str]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        count = self.count

        dim = self.dim

        fields = self.fields

        metric: Union[None, str]
        metric = self.metric

        name = self.name

        vectors = self.vectors

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "count": count,
                "dim": dim,
                "fields": fields,
                "metric": metric,
                "name": name,
                "vectors": vectors,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        count = d.pop("count")

        dim = d.pop("dim")

        fields = cast(list[str], d.pop("fields"))

        def _parse_metric(data: object) -> Union[None, str]:
            if data is None:
                return data
            return cast(Union[None, str], data)

        metric = _parse_metric(d.pop("metric"))

        name = d.pop("name")

        vectors = cast(list[str], d.pop("vectors"))

        collection_out = cls(
            count=count,
            dim=dim,
            fields=fields,
            metric=metric,
            name=name,
            vectors=vectors,
        )

        collection_out.additional_properties = d
        return collection_out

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
