from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.match_out import MatchOut
    from ..models.search_chunk_out import SearchChunkOut
    from ..models.used_config_out import UsedConfigOut


T = TypeVar("T", bound="KbSearchResponse")


@_attrs_define
class KbSearchResponse:
    """
    Attributes:
        chunks (list['SearchChunkOut']):
        used (UsedConfigOut):
        match (Union['MatchOut', None, Unset]):
    """

    chunks: list["SearchChunkOut"]
    used: "UsedConfigOut"
    match: Union["MatchOut", None, Unset] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        from ..models.match_out import MatchOut

        chunks = []
        for chunks_item_data in self.chunks:
            chunks_item = chunks_item_data.to_dict()
            chunks.append(chunks_item)

        used = self.used.to_dict()

        match: Union[None, Unset, dict[str, Any]]
        if isinstance(self.match, Unset):
            match = UNSET
        elif isinstance(self.match, MatchOut):
            match = self.match.to_dict()
        else:
            match = self.match

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "chunks": chunks,
                "used": used,
            }
        )
        if match is not UNSET:
            field_dict["match"] = match

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.match_out import MatchOut
        from ..models.search_chunk_out import SearchChunkOut
        from ..models.used_config_out import UsedConfigOut

        d = dict(src_dict)
        chunks = []
        _chunks = d.pop("chunks")
        for chunks_item_data in _chunks:
            chunks_item = SearchChunkOut.from_dict(chunks_item_data)

            chunks.append(chunks_item)

        used = UsedConfigOut.from_dict(d.pop("used"))

        def _parse_match(data: object) -> Union["MatchOut", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                match_type_0 = MatchOut.from_dict(data)

                return match_type_0
            except:  # noqa: E722
                pass
            return cast(Union["MatchOut", None, Unset], data)

        match = _parse_match(d.pop("match", UNSET))

        kb_search_response = cls(
            chunks=chunks,
            used=used,
            match=match,
        )

        kb_search_response.additional_properties = d
        return kb_search_response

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
