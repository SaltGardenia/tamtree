from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.kb_answer_request_filters_mode import KbAnswerRequestFiltersMode
from ..models.kb_answer_request_order import KbAnswerRequestOrder
from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.kb_answer_request_filters_type_0 import KbAnswerRequestFiltersType0


T = TypeVar("T", bound="KbAnswerRequest")


@_attrs_define
class KbAnswerRequest:
    """4.6: a search, then an answer written from what it found.

    Attributes:
        query (str):
        agent_id (Union[None, Unset, str]):
        alpha (Union[None, Unset, float]):
        also_search (Union[Unset, list[str]]):
        budget_profile (Union[None, Unset, str]):
        explain (Union[Unset, bool]):  Default: False.
        filters (Union['KbAnswerRequestFiltersType0', None, Unset]):
        filters_mode (Union[Unset, KbAnswerRequestFiltersMode]):  Default: KbAnswerRequestFiltersMode.MERGE.
        full_context (Union[None, Unset, bool]):
        k (Union[None, Unset, int]):
        max_rounds (Union[None, Unset, int]):
        mode (Union[None, Unset, str]):
        neighbor_radius (Union[None, Unset, int]):
        no_floor (Union[Unset, bool]):  Default: False.
        order (Union[Unset, KbAnswerRequestOrder]):  Default: KbAnswerRequestOrder.RANK.
        principal (Union[None, Unset, str]):
        profile (Union[Unset, str]):  Default: ''.
        rerank (Union[None, Unset, bool]):
        threshold (Union[None, Unset, float]):
        token_budget (Union[None, Unset, int]):
        transforms (Union[None, Unset, list[str]]):
    """

    query: str
    agent_id: Union[None, Unset, str] = UNSET
    alpha: Union[None, Unset, float] = UNSET
    also_search: Union[Unset, list[str]] = UNSET
    budget_profile: Union[None, Unset, str] = UNSET
    explain: Union[Unset, bool] = False
    filters: Union["KbAnswerRequestFiltersType0", None, Unset] = UNSET
    filters_mode: Union[Unset, KbAnswerRequestFiltersMode] = KbAnswerRequestFiltersMode.MERGE
    full_context: Union[None, Unset, bool] = UNSET
    k: Union[None, Unset, int] = UNSET
    max_rounds: Union[None, Unset, int] = UNSET
    mode: Union[None, Unset, str] = UNSET
    neighbor_radius: Union[None, Unset, int] = UNSET
    no_floor: Union[Unset, bool] = False
    order: Union[Unset, KbAnswerRequestOrder] = KbAnswerRequestOrder.RANK
    principal: Union[None, Unset, str] = UNSET
    profile: Union[Unset, str] = ""
    rerank: Union[None, Unset, bool] = UNSET
    threshold: Union[None, Unset, float] = UNSET
    token_budget: Union[None, Unset, int] = UNSET
    transforms: Union[None, Unset, list[str]] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        from ..models.kb_answer_request_filters_type_0 import KbAnswerRequestFiltersType0

        query = self.query

        agent_id: Union[None, Unset, str]
        if isinstance(self.agent_id, Unset):
            agent_id = UNSET
        else:
            agent_id = self.agent_id

        alpha: Union[None, Unset, float]
        if isinstance(self.alpha, Unset):
            alpha = UNSET
        else:
            alpha = self.alpha

        also_search: Union[Unset, list[str]] = UNSET
        if not isinstance(self.also_search, Unset):
            also_search = self.also_search

        budget_profile: Union[None, Unset, str]
        if isinstance(self.budget_profile, Unset):
            budget_profile = UNSET
        else:
            budget_profile = self.budget_profile

        explain = self.explain

        filters: Union[None, Unset, dict[str, Any]]
        if isinstance(self.filters, Unset):
            filters = UNSET
        elif isinstance(self.filters, KbAnswerRequestFiltersType0):
            filters = self.filters.to_dict()
        else:
            filters = self.filters

        filters_mode: Union[Unset, str] = UNSET
        if not isinstance(self.filters_mode, Unset):
            filters_mode = self.filters_mode.value

        full_context: Union[None, Unset, bool]
        if isinstance(self.full_context, Unset):
            full_context = UNSET
        else:
            full_context = self.full_context

        k: Union[None, Unset, int]
        if isinstance(self.k, Unset):
            k = UNSET
        else:
            k = self.k

        max_rounds: Union[None, Unset, int]
        if isinstance(self.max_rounds, Unset):
            max_rounds = UNSET
        else:
            max_rounds = self.max_rounds

        mode: Union[None, Unset, str]
        if isinstance(self.mode, Unset):
            mode = UNSET
        else:
            mode = self.mode

        neighbor_radius: Union[None, Unset, int]
        if isinstance(self.neighbor_radius, Unset):
            neighbor_radius = UNSET
        else:
            neighbor_radius = self.neighbor_radius

        no_floor = self.no_floor

        order: Union[Unset, str] = UNSET
        if not isinstance(self.order, Unset):
            order = self.order.value

        principal: Union[None, Unset, str]
        if isinstance(self.principal, Unset):
            principal = UNSET
        else:
            principal = self.principal

        profile = self.profile

        rerank: Union[None, Unset, bool]
        if isinstance(self.rerank, Unset):
            rerank = UNSET
        else:
            rerank = self.rerank

        threshold: Union[None, Unset, float]
        if isinstance(self.threshold, Unset):
            threshold = UNSET
        else:
            threshold = self.threshold

        token_budget: Union[None, Unset, int]
        if isinstance(self.token_budget, Unset):
            token_budget = UNSET
        else:
            token_budget = self.token_budget

        transforms: Union[None, Unset, list[str]]
        if isinstance(self.transforms, Unset):
            transforms = UNSET
        elif isinstance(self.transforms, list):
            transforms = self.transforms

        else:
            transforms = self.transforms

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "query": query,
            }
        )
        if agent_id is not UNSET:
            field_dict["agent_id"] = agent_id
        if alpha is not UNSET:
            field_dict["alpha"] = alpha
        if also_search is not UNSET:
            field_dict["also_search"] = also_search
        if budget_profile is not UNSET:
            field_dict["budget_profile"] = budget_profile
        if explain is not UNSET:
            field_dict["explain"] = explain
        if filters is not UNSET:
            field_dict["filters"] = filters
        if filters_mode is not UNSET:
            field_dict["filters_mode"] = filters_mode
        if full_context is not UNSET:
            field_dict["full_context"] = full_context
        if k is not UNSET:
            field_dict["k"] = k
        if max_rounds is not UNSET:
            field_dict["max_rounds"] = max_rounds
        if mode is not UNSET:
            field_dict["mode"] = mode
        if neighbor_radius is not UNSET:
            field_dict["neighbor_radius"] = neighbor_radius
        if no_floor is not UNSET:
            field_dict["no_floor"] = no_floor
        if order is not UNSET:
            field_dict["order"] = order
        if principal is not UNSET:
            field_dict["principal"] = principal
        if profile is not UNSET:
            field_dict["profile"] = profile
        if rerank is not UNSET:
            field_dict["rerank"] = rerank
        if threshold is not UNSET:
            field_dict["threshold"] = threshold
        if token_budget is not UNSET:
            field_dict["token_budget"] = token_budget
        if transforms is not UNSET:
            field_dict["transforms"] = transforms

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.kb_answer_request_filters_type_0 import KbAnswerRequestFiltersType0

        d = dict(src_dict)
        query = d.pop("query")

        def _parse_agent_id(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        agent_id = _parse_agent_id(d.pop("agent_id", UNSET))

        def _parse_alpha(data: object) -> Union[None, Unset, float]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, float], data)

        alpha = _parse_alpha(d.pop("alpha", UNSET))

        also_search = cast(list[str], d.pop("also_search", UNSET))

        def _parse_budget_profile(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        budget_profile = _parse_budget_profile(d.pop("budget_profile", UNSET))

        explain = d.pop("explain", UNSET)

        def _parse_filters(data: object) -> Union["KbAnswerRequestFiltersType0", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                filters_type_0 = KbAnswerRequestFiltersType0.from_dict(data)

                return filters_type_0
            except:  # noqa: E722
                pass
            return cast(Union["KbAnswerRequestFiltersType0", None, Unset], data)

        filters = _parse_filters(d.pop("filters", UNSET))

        _filters_mode = d.pop("filters_mode", UNSET)
        filters_mode: Union[Unset, KbAnswerRequestFiltersMode]
        if isinstance(_filters_mode, Unset):
            filters_mode = UNSET
        else:
            filters_mode = KbAnswerRequestFiltersMode(_filters_mode)

        def _parse_full_context(data: object) -> Union[None, Unset, bool]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, bool], data)

        full_context = _parse_full_context(d.pop("full_context", UNSET))

        def _parse_k(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        k = _parse_k(d.pop("k", UNSET))

        def _parse_max_rounds(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        max_rounds = _parse_max_rounds(d.pop("max_rounds", UNSET))

        def _parse_mode(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        mode = _parse_mode(d.pop("mode", UNSET))

        def _parse_neighbor_radius(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        neighbor_radius = _parse_neighbor_radius(d.pop("neighbor_radius", UNSET))

        no_floor = d.pop("no_floor", UNSET)

        _order = d.pop("order", UNSET)
        order: Union[Unset, KbAnswerRequestOrder]
        if isinstance(_order, Unset):
            order = UNSET
        else:
            order = KbAnswerRequestOrder(_order)

        def _parse_principal(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        principal = _parse_principal(d.pop("principal", UNSET))

        profile = d.pop("profile", UNSET)

        def _parse_rerank(data: object) -> Union[None, Unset, bool]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, bool], data)

        rerank = _parse_rerank(d.pop("rerank", UNSET))

        def _parse_threshold(data: object) -> Union[None, Unset, float]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, float], data)

        threshold = _parse_threshold(d.pop("threshold", UNSET))

        def _parse_token_budget(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        token_budget = _parse_token_budget(d.pop("token_budget", UNSET))

        def _parse_transforms(data: object) -> Union[None, Unset, list[str]]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, list):
                    raise TypeError()
                transforms_type_0 = cast(list[str], data)

                return transforms_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, Unset, list[str]], data)

        transforms = _parse_transforms(d.pop("transforms", UNSET))

        kb_answer_request = cls(
            query=query,
            agent_id=agent_id,
            alpha=alpha,
            also_search=also_search,
            budget_profile=budget_profile,
            explain=explain,
            filters=filters,
            filters_mode=filters_mode,
            full_context=full_context,
            k=k,
            max_rounds=max_rounds,
            mode=mode,
            neighbor_radius=neighbor_radius,
            no_floor=no_floor,
            order=order,
            principal=principal,
            profile=profile,
            rerank=rerank,
            threshold=threshold,
            token_budget=token_budget,
            transforms=transforms,
        )

        kb_answer_request.additional_properties = d
        return kb_answer_request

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
