from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.kb_create_backing_type_0 import KbCreateBackingType0
from ..models.kb_create_mode import KbCreateMode
from ..models.kb_create_status import KbCreateStatus
from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.attached_in import AttachedIn
    from ..models.kb_create_draft import KbCreateDraft
    from ..models.kb_create_provider_config import KbCreateProviderConfig
    from ..models.kb_create_retriever_filters import KbCreateRetrieverFilters
    from ..models.kb_pipeline import KbPipeline
    from ..models.kb_query_pipeline import KbQueryPipeline
    from ..models.prep_in import PrepIn


T = TypeVar("T", bound="KbCreate")


@_attrs_define
class KbCreate:
    """
    Attributes:
        name (str):
        attached (Union['AttachedIn', None, Unset]):
        backing (Union[KbCreateBackingType0, None, Unset]):
        chunk_overlap_pct (Union[Unset, int]):  Default: 15.
        chunk_strategy (Union[Unset, str]):  Default: 'auto'.
        chunk_target_tokens (Union[Unset, int]):  Default: 800.
        description (Union[Unset, str]):  Default: ''.
        distance_metric (Union[Unset, str]):  Default: 'cosine'.
        draft (Union[Unset, KbCreateDraft]):
        embed_profile (Union[Unset, str]):  Default: ''.
        mode (Union[Unset, KbCreateMode]):  Default: KbCreateMode.MANAGED.
        pipeline (Union['KbPipeline', None, Unset]):
        prep (Union['PrepIn', None, Unset]):
        provider (Union[None, Unset, str]):
        provider_config (Union[Unset, KbCreateProviderConfig]):
        query_pipeline (Union['KbQueryPipeline', None, Unset]):
        rerank_profile (Union[Unset, str]):  Default: ''.
        rerank_top_n (Union[None, Unset, int]):
        restricted (Union[Unset, bool]):  Default: False.
        retriever_filters (Union[Unset, KbCreateRetrieverFilters]):
        retriever_hybrid_alpha (Union[None, Unset, float]):
        retriever_min_score (Union[None, Unset, float]):
        retriever_mode (Union[Unset, str]):  Default: 'hybrid'.
        retriever_neighbor_radius (Union[Unset, int]):  Default: 0.
        retriever_top_k (Union[Unset, int]):  Default: 5.
        status (Union[Unset, KbCreateStatus]):  Default: KbCreateStatus.ACTIVE.
        sync_frequency (Union[Unset, str]):  Default: 'manual'.
        vector_store_connection_id (Union[None, Unset, str]):
    """

    name: str
    attached: Union["AttachedIn", None, Unset] = UNSET
    backing: Union[KbCreateBackingType0, None, Unset] = UNSET
    chunk_overlap_pct: Union[Unset, int] = 15
    chunk_strategy: Union[Unset, str] = "auto"
    chunk_target_tokens: Union[Unset, int] = 800
    description: Union[Unset, str] = ""
    distance_metric: Union[Unset, str] = "cosine"
    draft: Union[Unset, "KbCreateDraft"] = UNSET
    embed_profile: Union[Unset, str] = ""
    mode: Union[Unset, KbCreateMode] = KbCreateMode.MANAGED
    pipeline: Union["KbPipeline", None, Unset] = UNSET
    prep: Union["PrepIn", None, Unset] = UNSET
    provider: Union[None, Unset, str] = UNSET
    provider_config: Union[Unset, "KbCreateProviderConfig"] = UNSET
    query_pipeline: Union["KbQueryPipeline", None, Unset] = UNSET
    rerank_profile: Union[Unset, str] = ""
    rerank_top_n: Union[None, Unset, int] = UNSET
    restricted: Union[Unset, bool] = False
    retriever_filters: Union[Unset, "KbCreateRetrieverFilters"] = UNSET
    retriever_hybrid_alpha: Union[None, Unset, float] = UNSET
    retriever_min_score: Union[None, Unset, float] = UNSET
    retriever_mode: Union[Unset, str] = "hybrid"
    retriever_neighbor_radius: Union[Unset, int] = 0
    retriever_top_k: Union[Unset, int] = 5
    status: Union[Unset, KbCreateStatus] = KbCreateStatus.ACTIVE
    sync_frequency: Union[Unset, str] = "manual"
    vector_store_connection_id: Union[None, Unset, str] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        from ..models.attached_in import AttachedIn
        from ..models.kb_pipeline import KbPipeline
        from ..models.kb_query_pipeline import KbQueryPipeline
        from ..models.prep_in import PrepIn

        name = self.name

        attached: Union[None, Unset, dict[str, Any]]
        if isinstance(self.attached, Unset):
            attached = UNSET
        elif isinstance(self.attached, AttachedIn):
            attached = self.attached.to_dict()
        else:
            attached = self.attached

        backing: Union[None, Unset, str]
        if isinstance(self.backing, Unset):
            backing = UNSET
        elif isinstance(self.backing, KbCreateBackingType0):
            backing = self.backing.value
        else:
            backing = self.backing

        chunk_overlap_pct = self.chunk_overlap_pct

        chunk_strategy = self.chunk_strategy

        chunk_target_tokens = self.chunk_target_tokens

        description = self.description

        distance_metric = self.distance_metric

        draft: Union[Unset, dict[str, Any]] = UNSET
        if not isinstance(self.draft, Unset):
            draft = self.draft.to_dict()

        embed_profile = self.embed_profile

        mode: Union[Unset, str] = UNSET
        if not isinstance(self.mode, Unset):
            mode = self.mode.value

        pipeline: Union[None, Unset, dict[str, Any]]
        if isinstance(self.pipeline, Unset):
            pipeline = UNSET
        elif isinstance(self.pipeline, KbPipeline):
            pipeline = self.pipeline.to_dict()
        else:
            pipeline = self.pipeline

        prep: Union[None, Unset, dict[str, Any]]
        if isinstance(self.prep, Unset):
            prep = UNSET
        elif isinstance(self.prep, PrepIn):
            prep = self.prep.to_dict()
        else:
            prep = self.prep

        provider: Union[None, Unset, str]
        if isinstance(self.provider, Unset):
            provider = UNSET
        else:
            provider = self.provider

        provider_config: Union[Unset, dict[str, Any]] = UNSET
        if not isinstance(self.provider_config, Unset):
            provider_config = self.provider_config.to_dict()

        query_pipeline: Union[None, Unset, dict[str, Any]]
        if isinstance(self.query_pipeline, Unset):
            query_pipeline = UNSET
        elif isinstance(self.query_pipeline, KbQueryPipeline):
            query_pipeline = self.query_pipeline.to_dict()
        else:
            query_pipeline = self.query_pipeline

        rerank_profile = self.rerank_profile

        rerank_top_n: Union[None, Unset, int]
        if isinstance(self.rerank_top_n, Unset):
            rerank_top_n = UNSET
        else:
            rerank_top_n = self.rerank_top_n

        restricted = self.restricted

        retriever_filters: Union[Unset, dict[str, Any]] = UNSET
        if not isinstance(self.retriever_filters, Unset):
            retriever_filters = self.retriever_filters.to_dict()

        retriever_hybrid_alpha: Union[None, Unset, float]
        if isinstance(self.retriever_hybrid_alpha, Unset):
            retriever_hybrid_alpha = UNSET
        else:
            retriever_hybrid_alpha = self.retriever_hybrid_alpha

        retriever_min_score: Union[None, Unset, float]
        if isinstance(self.retriever_min_score, Unset):
            retriever_min_score = UNSET
        else:
            retriever_min_score = self.retriever_min_score

        retriever_mode = self.retriever_mode

        retriever_neighbor_radius = self.retriever_neighbor_radius

        retriever_top_k = self.retriever_top_k

        status: Union[Unset, str] = UNSET
        if not isinstance(self.status, Unset):
            status = self.status.value

        sync_frequency = self.sync_frequency

        vector_store_connection_id: Union[None, Unset, str]
        if isinstance(self.vector_store_connection_id, Unset):
            vector_store_connection_id = UNSET
        else:
            vector_store_connection_id = self.vector_store_connection_id

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "name": name,
            }
        )
        if attached is not UNSET:
            field_dict["attached"] = attached
        if backing is not UNSET:
            field_dict["backing"] = backing
        if chunk_overlap_pct is not UNSET:
            field_dict["chunk_overlap_pct"] = chunk_overlap_pct
        if chunk_strategy is not UNSET:
            field_dict["chunk_strategy"] = chunk_strategy
        if chunk_target_tokens is not UNSET:
            field_dict["chunk_target_tokens"] = chunk_target_tokens
        if description is not UNSET:
            field_dict["description"] = description
        if distance_metric is not UNSET:
            field_dict["distance_metric"] = distance_metric
        if draft is not UNSET:
            field_dict["draft"] = draft
        if embed_profile is not UNSET:
            field_dict["embed_profile"] = embed_profile
        if mode is not UNSET:
            field_dict["mode"] = mode
        if pipeline is not UNSET:
            field_dict["pipeline"] = pipeline
        if prep is not UNSET:
            field_dict["prep"] = prep
        if provider is not UNSET:
            field_dict["provider"] = provider
        if provider_config is not UNSET:
            field_dict["provider_config"] = provider_config
        if query_pipeline is not UNSET:
            field_dict["query_pipeline"] = query_pipeline
        if rerank_profile is not UNSET:
            field_dict["rerank_profile"] = rerank_profile
        if rerank_top_n is not UNSET:
            field_dict["rerank_top_n"] = rerank_top_n
        if restricted is not UNSET:
            field_dict["restricted"] = restricted
        if retriever_filters is not UNSET:
            field_dict["retriever_filters"] = retriever_filters
        if retriever_hybrid_alpha is not UNSET:
            field_dict["retriever_hybrid_alpha"] = retriever_hybrid_alpha
        if retriever_min_score is not UNSET:
            field_dict["retriever_min_score"] = retriever_min_score
        if retriever_mode is not UNSET:
            field_dict["retriever_mode"] = retriever_mode
        if retriever_neighbor_radius is not UNSET:
            field_dict["retriever_neighbor_radius"] = retriever_neighbor_radius
        if retriever_top_k is not UNSET:
            field_dict["retriever_top_k"] = retriever_top_k
        if status is not UNSET:
            field_dict["status"] = status
        if sync_frequency is not UNSET:
            field_dict["sync_frequency"] = sync_frequency
        if vector_store_connection_id is not UNSET:
            field_dict["vector_store_connection_id"] = vector_store_connection_id

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.attached_in import AttachedIn
        from ..models.kb_create_draft import KbCreateDraft
        from ..models.kb_create_provider_config import KbCreateProviderConfig
        from ..models.kb_create_retriever_filters import KbCreateRetrieverFilters
        from ..models.kb_pipeline import KbPipeline
        from ..models.kb_query_pipeline import KbQueryPipeline
        from ..models.prep_in import PrepIn

        d = dict(src_dict)
        name = d.pop("name")

        def _parse_attached(data: object) -> Union["AttachedIn", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                attached_type_0 = AttachedIn.from_dict(data)

                return attached_type_0
            except:  # noqa: E722
                pass
            return cast(Union["AttachedIn", None, Unset], data)

        attached = _parse_attached(d.pop("attached", UNSET))

        def _parse_backing(data: object) -> Union[KbCreateBackingType0, None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                backing_type_0 = KbCreateBackingType0(data)

                return backing_type_0
            except:  # noqa: E722
                pass
            return cast(Union[KbCreateBackingType0, None, Unset], data)

        backing = _parse_backing(d.pop("backing", UNSET))

        chunk_overlap_pct = d.pop("chunk_overlap_pct", UNSET)

        chunk_strategy = d.pop("chunk_strategy", UNSET)

        chunk_target_tokens = d.pop("chunk_target_tokens", UNSET)

        description = d.pop("description", UNSET)

        distance_metric = d.pop("distance_metric", UNSET)

        _draft = d.pop("draft", UNSET)
        draft: Union[Unset, KbCreateDraft]
        if isinstance(_draft, Unset):
            draft = UNSET
        else:
            draft = KbCreateDraft.from_dict(_draft)

        embed_profile = d.pop("embed_profile", UNSET)

        _mode = d.pop("mode", UNSET)
        mode: Union[Unset, KbCreateMode]
        if isinstance(_mode, Unset):
            mode = UNSET
        else:
            mode = KbCreateMode(_mode)

        def _parse_pipeline(data: object) -> Union["KbPipeline", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                pipeline_type_0 = KbPipeline.from_dict(data)

                return pipeline_type_0
            except:  # noqa: E722
                pass
            return cast(Union["KbPipeline", None, Unset], data)

        pipeline = _parse_pipeline(d.pop("pipeline", UNSET))

        def _parse_prep(data: object) -> Union["PrepIn", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                prep_type_0 = PrepIn.from_dict(data)

                return prep_type_0
            except:  # noqa: E722
                pass
            return cast(Union["PrepIn", None, Unset], data)

        prep = _parse_prep(d.pop("prep", UNSET))

        def _parse_provider(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        provider = _parse_provider(d.pop("provider", UNSET))

        _provider_config = d.pop("provider_config", UNSET)
        provider_config: Union[Unset, KbCreateProviderConfig]
        if isinstance(_provider_config, Unset):
            provider_config = UNSET
        else:
            provider_config = KbCreateProviderConfig.from_dict(_provider_config)

        def _parse_query_pipeline(data: object) -> Union["KbQueryPipeline", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                query_pipeline_type_0 = KbQueryPipeline.from_dict(data)

                return query_pipeline_type_0
            except:  # noqa: E722
                pass
            return cast(Union["KbQueryPipeline", None, Unset], data)

        query_pipeline = _parse_query_pipeline(d.pop("query_pipeline", UNSET))

        rerank_profile = d.pop("rerank_profile", UNSET)

        def _parse_rerank_top_n(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        rerank_top_n = _parse_rerank_top_n(d.pop("rerank_top_n", UNSET))

        restricted = d.pop("restricted", UNSET)

        _retriever_filters = d.pop("retriever_filters", UNSET)
        retriever_filters: Union[Unset, KbCreateRetrieverFilters]
        if isinstance(_retriever_filters, Unset):
            retriever_filters = UNSET
        else:
            retriever_filters = KbCreateRetrieverFilters.from_dict(_retriever_filters)

        def _parse_retriever_hybrid_alpha(data: object) -> Union[None, Unset, float]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, float], data)

        retriever_hybrid_alpha = _parse_retriever_hybrid_alpha(d.pop("retriever_hybrid_alpha", UNSET))

        def _parse_retriever_min_score(data: object) -> Union[None, Unset, float]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, float], data)

        retriever_min_score = _parse_retriever_min_score(d.pop("retriever_min_score", UNSET))

        retriever_mode = d.pop("retriever_mode", UNSET)

        retriever_neighbor_radius = d.pop("retriever_neighbor_radius", UNSET)

        retriever_top_k = d.pop("retriever_top_k", UNSET)

        _status = d.pop("status", UNSET)
        status: Union[Unset, KbCreateStatus]
        if isinstance(_status, Unset):
            status = UNSET
        else:
            status = KbCreateStatus(_status)

        sync_frequency = d.pop("sync_frequency", UNSET)

        def _parse_vector_store_connection_id(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        vector_store_connection_id = _parse_vector_store_connection_id(d.pop("vector_store_connection_id", UNSET))

        kb_create = cls(
            name=name,
            attached=attached,
            backing=backing,
            chunk_overlap_pct=chunk_overlap_pct,
            chunk_strategy=chunk_strategy,
            chunk_target_tokens=chunk_target_tokens,
            description=description,
            distance_metric=distance_metric,
            draft=draft,
            embed_profile=embed_profile,
            mode=mode,
            pipeline=pipeline,
            prep=prep,
            provider=provider,
            provider_config=provider_config,
            query_pipeline=query_pipeline,
            rerank_profile=rerank_profile,
            rerank_top_n=rerank_top_n,
            restricted=restricted,
            retriever_filters=retriever_filters,
            retriever_hybrid_alpha=retriever_hybrid_alpha,
            retriever_min_score=retriever_min_score,
            retriever_mode=retriever_mode,
            retriever_neighbor_radius=retriever_neighbor_radius,
            retriever_top_k=retriever_top_k,
            status=status,
            sync_frequency=sync_frequency,
            vector_store_connection_id=vector_store_connection_id,
        )

        kb_create.additional_properties = d
        return kb_create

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
