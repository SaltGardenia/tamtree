import datetime
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field
from dateutil.parser import isoparse

from ..models.kb_out_mode import KbOutMode
from ..models.kb_out_status import KbOutStatus
from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.attached_in import AttachedIn
    from ..models.kb_index_out import KbIndexOut
    from ..models.kb_out_draft import KbOutDraft
    from ..models.kb_out_pipeline_type_0 import KbOutPipelineType0
    from ..models.kb_out_prep import KbOutPrep
    from ..models.kb_out_provider_config import KbOutProviderConfig
    from ..models.kb_out_query_pipeline_type_0 import KbOutQueryPipelineType0
    from ..models.kb_out_retriever_filters import KbOutRetrieverFilters


T = TypeVar("T", bound="KbOut")


@_attrs_define
class KbOut:
    """
    Attributes:
        active_document_count (int):
        backing (Union[None, str]):
        chunk_count (int):
        chunk_overlap_pct (int):
        chunk_strategy (str):
        chunk_target_tokens (int):
        created_at (datetime.datetime):
        description (str):
        distance_metric (str):
        document_count (int):
        embed_dim (int):
        embed_model (str):
        embed_profile (str):
        error_document_count (int):
        id (str):
        last_synced_at (Union[None, datetime.datetime]):
        name (str):
        prep (KbOutPrep):
        provider (Union[None, str]):
        provider_config (KbOutProviderConfig):
        rerank_profile (str):
        rerank_top_n (Union[None, int]):
        retriever_filters (KbOutRetrieverFilters):
        retriever_hybrid_alpha (Union[None, float]):
        retriever_min_score (Union[None, float]):
        retriever_mode (str):
        retriever_neighbor_radius (int):
        retriever_top_k (int):
        sync_frequency (str):
        updated_at (datetime.datetime):
        vector_store (str):
        vector_store_connection_id (Union[None, str]):
        attached (Union['AttachedIn', None, Unset]):
        draft (Union[Unset, KbOutDraft]):
        index (Union['KbIndexOut', None, Unset]):
        mode (Union[Unset, KbOutMode]):  Default: KbOutMode.MANAGED.
        pipeline (Union['KbOutPipelineType0', None, Unset]):
        query_pipeline (Union['KbOutQueryPipelineType0', None, Unset]):
        restricted (Union[Unset, bool]):  Default: False.
        status (Union[Unset, KbOutStatus]):  Default: KbOutStatus.ACTIVE.
    """

    active_document_count: int
    backing: Union[None, str]
    chunk_count: int
    chunk_overlap_pct: int
    chunk_strategy: str
    chunk_target_tokens: int
    created_at: datetime.datetime
    description: str
    distance_metric: str
    document_count: int
    embed_dim: int
    embed_model: str
    embed_profile: str
    error_document_count: int
    id: str
    last_synced_at: Union[None, datetime.datetime]
    name: str
    prep: "KbOutPrep"
    provider: Union[None, str]
    provider_config: "KbOutProviderConfig"
    rerank_profile: str
    rerank_top_n: Union[None, int]
    retriever_filters: "KbOutRetrieverFilters"
    retriever_hybrid_alpha: Union[None, float]
    retriever_min_score: Union[None, float]
    retriever_mode: str
    retriever_neighbor_radius: int
    retriever_top_k: int
    sync_frequency: str
    updated_at: datetime.datetime
    vector_store: str
    vector_store_connection_id: Union[None, str]
    attached: Union["AttachedIn", None, Unset] = UNSET
    draft: Union[Unset, "KbOutDraft"] = UNSET
    index: Union["KbIndexOut", None, Unset] = UNSET
    mode: Union[Unset, KbOutMode] = KbOutMode.MANAGED
    pipeline: Union["KbOutPipelineType0", None, Unset] = UNSET
    query_pipeline: Union["KbOutQueryPipelineType0", None, Unset] = UNSET
    restricted: Union[Unset, bool] = False
    status: Union[Unset, KbOutStatus] = KbOutStatus.ACTIVE
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        from ..models.attached_in import AttachedIn
        from ..models.kb_index_out import KbIndexOut
        from ..models.kb_out_pipeline_type_0 import KbOutPipelineType0
        from ..models.kb_out_query_pipeline_type_0 import KbOutQueryPipelineType0

        active_document_count = self.active_document_count

        backing: Union[None, str]
        backing = self.backing

        chunk_count = self.chunk_count

        chunk_overlap_pct = self.chunk_overlap_pct

        chunk_strategy = self.chunk_strategy

        chunk_target_tokens = self.chunk_target_tokens

        created_at = self.created_at.isoformat()

        description = self.description

        distance_metric = self.distance_metric

        document_count = self.document_count

        embed_dim = self.embed_dim

        embed_model = self.embed_model

        embed_profile = self.embed_profile

        error_document_count = self.error_document_count

        id = self.id

        last_synced_at: Union[None, str]
        if isinstance(self.last_synced_at, datetime.datetime):
            last_synced_at = self.last_synced_at.isoformat()
        else:
            last_synced_at = self.last_synced_at

        name = self.name

        prep = self.prep.to_dict()

        provider: Union[None, str]
        provider = self.provider

        provider_config = self.provider_config.to_dict()

        rerank_profile = self.rerank_profile

        rerank_top_n: Union[None, int]
        rerank_top_n = self.rerank_top_n

        retriever_filters = self.retriever_filters.to_dict()

        retriever_hybrid_alpha: Union[None, float]
        retriever_hybrid_alpha = self.retriever_hybrid_alpha

        retriever_min_score: Union[None, float]
        retriever_min_score = self.retriever_min_score

        retriever_mode = self.retriever_mode

        retriever_neighbor_radius = self.retriever_neighbor_radius

        retriever_top_k = self.retriever_top_k

        sync_frequency = self.sync_frequency

        updated_at = self.updated_at.isoformat()

        vector_store = self.vector_store

        vector_store_connection_id: Union[None, str]
        vector_store_connection_id = self.vector_store_connection_id

        attached: Union[None, Unset, dict[str, Any]]
        if isinstance(self.attached, Unset):
            attached = UNSET
        elif isinstance(self.attached, AttachedIn):
            attached = self.attached.to_dict()
        else:
            attached = self.attached

        draft: Union[Unset, dict[str, Any]] = UNSET
        if not isinstance(self.draft, Unset):
            draft = self.draft.to_dict()

        index: Union[None, Unset, dict[str, Any]]
        if isinstance(self.index, Unset):
            index = UNSET
        elif isinstance(self.index, KbIndexOut):
            index = self.index.to_dict()
        else:
            index = self.index

        mode: Union[Unset, str] = UNSET
        if not isinstance(self.mode, Unset):
            mode = self.mode.value

        pipeline: Union[None, Unset, dict[str, Any]]
        if isinstance(self.pipeline, Unset):
            pipeline = UNSET
        elif isinstance(self.pipeline, KbOutPipelineType0):
            pipeline = self.pipeline.to_dict()
        else:
            pipeline = self.pipeline

        query_pipeline: Union[None, Unset, dict[str, Any]]
        if isinstance(self.query_pipeline, Unset):
            query_pipeline = UNSET
        elif isinstance(self.query_pipeline, KbOutQueryPipelineType0):
            query_pipeline = self.query_pipeline.to_dict()
        else:
            query_pipeline = self.query_pipeline

        restricted = self.restricted

        status: Union[Unset, str] = UNSET
        if not isinstance(self.status, Unset):
            status = self.status.value

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "active_document_count": active_document_count,
                "backing": backing,
                "chunk_count": chunk_count,
                "chunk_overlap_pct": chunk_overlap_pct,
                "chunk_strategy": chunk_strategy,
                "chunk_target_tokens": chunk_target_tokens,
                "created_at": created_at,
                "description": description,
                "distance_metric": distance_metric,
                "document_count": document_count,
                "embed_dim": embed_dim,
                "embed_model": embed_model,
                "embed_profile": embed_profile,
                "error_document_count": error_document_count,
                "id": id,
                "last_synced_at": last_synced_at,
                "name": name,
                "prep": prep,
                "provider": provider,
                "provider_config": provider_config,
                "rerank_profile": rerank_profile,
                "rerank_top_n": rerank_top_n,
                "retriever_filters": retriever_filters,
                "retriever_hybrid_alpha": retriever_hybrid_alpha,
                "retriever_min_score": retriever_min_score,
                "retriever_mode": retriever_mode,
                "retriever_neighbor_radius": retriever_neighbor_radius,
                "retriever_top_k": retriever_top_k,
                "sync_frequency": sync_frequency,
                "updated_at": updated_at,
                "vector_store": vector_store,
                "vector_store_connection_id": vector_store_connection_id,
            }
        )
        if attached is not UNSET:
            field_dict["attached"] = attached
        if draft is not UNSET:
            field_dict["draft"] = draft
        if index is not UNSET:
            field_dict["index"] = index
        if mode is not UNSET:
            field_dict["mode"] = mode
        if pipeline is not UNSET:
            field_dict["pipeline"] = pipeline
        if query_pipeline is not UNSET:
            field_dict["query_pipeline"] = query_pipeline
        if restricted is not UNSET:
            field_dict["restricted"] = restricted
        if status is not UNSET:
            field_dict["status"] = status

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.attached_in import AttachedIn
        from ..models.kb_index_out import KbIndexOut
        from ..models.kb_out_draft import KbOutDraft
        from ..models.kb_out_pipeline_type_0 import KbOutPipelineType0
        from ..models.kb_out_prep import KbOutPrep
        from ..models.kb_out_provider_config import KbOutProviderConfig
        from ..models.kb_out_query_pipeline_type_0 import KbOutQueryPipelineType0
        from ..models.kb_out_retriever_filters import KbOutRetrieverFilters

        d = dict(src_dict)
        active_document_count = d.pop("active_document_count")

        def _parse_backing(data: object) -> Union[None, str]:
            if data is None:
                return data
            return cast(Union[None, str], data)

        backing = _parse_backing(d.pop("backing"))

        chunk_count = d.pop("chunk_count")

        chunk_overlap_pct = d.pop("chunk_overlap_pct")

        chunk_strategy = d.pop("chunk_strategy")

        chunk_target_tokens = d.pop("chunk_target_tokens")

        created_at = isoparse(d.pop("created_at"))

        description = d.pop("description")

        distance_metric = d.pop("distance_metric")

        document_count = d.pop("document_count")

        embed_dim = d.pop("embed_dim")

        embed_model = d.pop("embed_model")

        embed_profile = d.pop("embed_profile")

        error_document_count = d.pop("error_document_count")

        id = d.pop("id")

        def _parse_last_synced_at(data: object) -> Union[None, datetime.datetime]:
            if data is None:
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                last_synced_at_type_0 = isoparse(data)

                return last_synced_at_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, datetime.datetime], data)

        last_synced_at = _parse_last_synced_at(d.pop("last_synced_at"))

        name = d.pop("name")

        prep = KbOutPrep.from_dict(d.pop("prep"))

        def _parse_provider(data: object) -> Union[None, str]:
            if data is None:
                return data
            return cast(Union[None, str], data)

        provider = _parse_provider(d.pop("provider"))

        provider_config = KbOutProviderConfig.from_dict(d.pop("provider_config"))

        rerank_profile = d.pop("rerank_profile")

        def _parse_rerank_top_n(data: object) -> Union[None, int]:
            if data is None:
                return data
            return cast(Union[None, int], data)

        rerank_top_n = _parse_rerank_top_n(d.pop("rerank_top_n"))

        retriever_filters = KbOutRetrieverFilters.from_dict(d.pop("retriever_filters"))

        def _parse_retriever_hybrid_alpha(data: object) -> Union[None, float]:
            if data is None:
                return data
            return cast(Union[None, float], data)

        retriever_hybrid_alpha = _parse_retriever_hybrid_alpha(d.pop("retriever_hybrid_alpha"))

        def _parse_retriever_min_score(data: object) -> Union[None, float]:
            if data is None:
                return data
            return cast(Union[None, float], data)

        retriever_min_score = _parse_retriever_min_score(d.pop("retriever_min_score"))

        retriever_mode = d.pop("retriever_mode")

        retriever_neighbor_radius = d.pop("retriever_neighbor_radius")

        retriever_top_k = d.pop("retriever_top_k")

        sync_frequency = d.pop("sync_frequency")

        updated_at = isoparse(d.pop("updated_at"))

        vector_store = d.pop("vector_store")

        def _parse_vector_store_connection_id(data: object) -> Union[None, str]:
            if data is None:
                return data
            return cast(Union[None, str], data)

        vector_store_connection_id = _parse_vector_store_connection_id(d.pop("vector_store_connection_id"))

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

        _draft = d.pop("draft", UNSET)
        draft: Union[Unset, KbOutDraft]
        if isinstance(_draft, Unset):
            draft = UNSET
        else:
            draft = KbOutDraft.from_dict(_draft)

        def _parse_index(data: object) -> Union["KbIndexOut", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                index_type_0 = KbIndexOut.from_dict(data)

                return index_type_0
            except:  # noqa: E722
                pass
            return cast(Union["KbIndexOut", None, Unset], data)

        index = _parse_index(d.pop("index", UNSET))

        _mode = d.pop("mode", UNSET)
        mode: Union[Unset, KbOutMode]
        if isinstance(_mode, Unset):
            mode = UNSET
        else:
            mode = KbOutMode(_mode)

        def _parse_pipeline(data: object) -> Union["KbOutPipelineType0", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                pipeline_type_0 = KbOutPipelineType0.from_dict(data)

                return pipeline_type_0
            except:  # noqa: E722
                pass
            return cast(Union["KbOutPipelineType0", None, Unset], data)

        pipeline = _parse_pipeline(d.pop("pipeline", UNSET))

        def _parse_query_pipeline(data: object) -> Union["KbOutQueryPipelineType0", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                query_pipeline_type_0 = KbOutQueryPipelineType0.from_dict(data)

                return query_pipeline_type_0
            except:  # noqa: E722
                pass
            return cast(Union["KbOutQueryPipelineType0", None, Unset], data)

        query_pipeline = _parse_query_pipeline(d.pop("query_pipeline", UNSET))

        restricted = d.pop("restricted", UNSET)

        _status = d.pop("status", UNSET)
        status: Union[Unset, KbOutStatus]
        if isinstance(_status, Unset):
            status = UNSET
        else:
            status = KbOutStatus(_status)

        kb_out = cls(
            active_document_count=active_document_count,
            backing=backing,
            chunk_count=chunk_count,
            chunk_overlap_pct=chunk_overlap_pct,
            chunk_strategy=chunk_strategy,
            chunk_target_tokens=chunk_target_tokens,
            created_at=created_at,
            description=description,
            distance_metric=distance_metric,
            document_count=document_count,
            embed_dim=embed_dim,
            embed_model=embed_model,
            embed_profile=embed_profile,
            error_document_count=error_document_count,
            id=id,
            last_synced_at=last_synced_at,
            name=name,
            prep=prep,
            provider=provider,
            provider_config=provider_config,
            rerank_profile=rerank_profile,
            rerank_top_n=rerank_top_n,
            retriever_filters=retriever_filters,
            retriever_hybrid_alpha=retriever_hybrid_alpha,
            retriever_min_score=retriever_min_score,
            retriever_mode=retriever_mode,
            retriever_neighbor_radius=retriever_neighbor_radius,
            retriever_top_k=retriever_top_k,
            sync_frequency=sync_frequency,
            updated_at=updated_at,
            vector_store=vector_store,
            vector_store_connection_id=vector_store_connection_id,
            attached=attached,
            draft=draft,
            index=index,
            mode=mode,
            pipeline=pipeline,
            query_pipeline=query_pipeline,
            restricted=restricted,
            status=status,
        )

        kb_out.additional_properties = d
        return kb_out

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
