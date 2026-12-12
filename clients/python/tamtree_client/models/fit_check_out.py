from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="FitCheckOut")


@_attrs_define
class FitCheckOut:
    """Whether vectors from `embed_profile` fit this connection's store.

    `ok` is `None` when a side could not be read (no embedding model, or a
    store that offers no probe): then `message` says what is unknown, and
    nothing is refused on a guess.

        Attributes:
            connection_name (str):
            message (str):
            metric (str):
            ok (Union[None, bool]):
            dim (Union[None, Unset, int]):
            max_dims (Union[None, Unset, int]):
            metrics (Union[Unset, list[str]]):
    """

    connection_name: str
    message: str
    metric: str
    ok: Union[None, bool]
    dim: Union[None, Unset, int] = UNSET
    max_dims: Union[None, Unset, int] = UNSET
    metrics: Union[Unset, list[str]] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        connection_name = self.connection_name

        message = self.message

        metric = self.metric

        ok: Union[None, bool]
        ok = self.ok

        dim: Union[None, Unset, int]
        if isinstance(self.dim, Unset):
            dim = UNSET
        else:
            dim = self.dim

        max_dims: Union[None, Unset, int]
        if isinstance(self.max_dims, Unset):
            max_dims = UNSET
        else:
            max_dims = self.max_dims

        metrics: Union[Unset, list[str]] = UNSET
        if not isinstance(self.metrics, Unset):
            metrics = self.metrics

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "connection_name": connection_name,
                "message": message,
                "metric": metric,
                "ok": ok,
            }
        )
        if dim is not UNSET:
            field_dict["dim"] = dim
        if max_dims is not UNSET:
            field_dict["max_dims"] = max_dims
        if metrics is not UNSET:
            field_dict["metrics"] = metrics

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        connection_name = d.pop("connection_name")

        message = d.pop("message")

        metric = d.pop("metric")

        def _parse_ok(data: object) -> Union[None, bool]:
            if data is None:
                return data
            return cast(Union[None, bool], data)

        ok = _parse_ok(d.pop("ok"))

        def _parse_dim(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        dim = _parse_dim(d.pop("dim", UNSET))

        def _parse_max_dims(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        max_dims = _parse_max_dims(d.pop("max_dims", UNSET))

        metrics = cast(list[str], d.pop("metrics", UNSET))

        fit_check_out = cls(
            connection_name=connection_name,
            message=message,
            metric=metric,
            ok=ok,
            dim=dim,
            max_dims=max_dims,
            metrics=metrics,
        )

        fit_check_out.additional_properties = d
        return fit_check_out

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
