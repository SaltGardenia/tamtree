from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="AttachedIn")


@_attrs_define
class AttachedIn:
    """The collection an attached knowledge base reads, and its mapping.

    Attributes:
        collection (str):
        text_field (str):
        id_field (Union[Unset, str]):  Default: ''.
        metadata_fields (Union[Unset, list[str]]):
        title_field (Union[Unset, str]):  Default: ''.
        uri_field (Union[Unset, str]):  Default: ''.
        vector (Union[Unset, str]):  Default: ''.
    """

    collection: str
    text_field: str
    id_field: Union[Unset, str] = ""
    metadata_fields: Union[Unset, list[str]] = UNSET
    title_field: Union[Unset, str] = ""
    uri_field: Union[Unset, str] = ""
    vector: Union[Unset, str] = ""
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        collection = self.collection

        text_field = self.text_field

        id_field = self.id_field

        metadata_fields: Union[Unset, list[str]] = UNSET
        if not isinstance(self.metadata_fields, Unset):
            metadata_fields = self.metadata_fields

        title_field = self.title_field

        uri_field = self.uri_field

        vector = self.vector

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "collection": collection,
                "text_field": text_field,
            }
        )
        if id_field is not UNSET:
            field_dict["id_field"] = id_field
        if metadata_fields is not UNSET:
            field_dict["metadata_fields"] = metadata_fields
        if title_field is not UNSET:
            field_dict["title_field"] = title_field
        if uri_field is not UNSET:
            field_dict["uri_field"] = uri_field
        if vector is not UNSET:
            field_dict["vector"] = vector

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        collection = d.pop("collection")

        text_field = d.pop("text_field")

        id_field = d.pop("id_field", UNSET)

        metadata_fields = cast(list[str], d.pop("metadata_fields", UNSET))

        title_field = d.pop("title_field", UNSET)

        uri_field = d.pop("uri_field", UNSET)

        vector = d.pop("vector", UNSET)

        attached_in = cls(
            collection=collection,
            text_field=text_field,
            id_field=id_field,
            metadata_fields=metadata_fields,
            title_field=title_field,
            uri_field=uri_field,
            vector=vector,
        )

        attached_in.additional_properties = d
        return attached_in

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
