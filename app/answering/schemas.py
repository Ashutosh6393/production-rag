from pydantic import BaseModel, ConfigDict, Field


class GeneratedAnswer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: str | None
    citation_chunk_ids: tuple[str, ...]


class AnswerCitation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1)
    chunk_id: str = Field(min_length=1)
    source_name: str = Field(min_length=1)
    page_numbers: tuple[int, ...]


class AnswerResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: str | None
    citations: tuple[AnswerCitation, ...]
