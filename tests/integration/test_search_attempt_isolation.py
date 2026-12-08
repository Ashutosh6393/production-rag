from unittest.mock import Mock
from uuid import uuid4

from qdrant_client import QdrantClient

from app.config import Settings
from app.ingestion.chunking.schemas import DocumentChunk
from app.ingestion.embeddings.schemas import EmbeddedChunk, EmbeddedDocument
from app.vector_store.qdrant.collection import QdrantCollectionManager
from app.vector_store.qdrant.store import QdrantVectorStore


def test_late_write_from_old_attempt_does_not_change_search():
    client = QdrantClient(":memory:")
    manager = Mock()
    manager.get_client.return_value = client
    settings = Settings(_env_file=None)
    store = QdrantVectorStore(manager, QdrantCollectionManager(manager, settings), settings)
    old_id, new_id = str(uuid4()), str(uuid4())

    def document(text):
        chunk = DocumentChunk(chunk_id="same", chunk_index=0, text=text, source_name="a.pdf", page_numbers=(1,),
                              metadata={"source_format": "pdf"})
        return EmbeddedDocument(model_name="test", chunks=(EmbeddedChunk(chunk=chunk, vector=(1.0, 0.0)),))

    try:
        store.upsert_document(document("new answer"), tenant_id="tenant", document_id="doc", version_id=new_id)
        store.upsert_document(document("old answer"), tenant_id="tenant", document_id="doc", version_id=old_id)
        result = store.search((1.0, 0.0), tenant_id="tenant", document_id="doc", version_id=new_id)
        assert [item.text for item in result] == ["new answer"]
        store.upsert_document(document("other tenant"), tenant_id="other", document_id="doc", version_id=old_id)
        store.delete_attempt(tenant_id="tenant", document_id="doc", version_id=old_id)
        assert store.search((1.0, 0.0), tenant_id="tenant", document_id="doc", version_id=old_id) == []
        assert [item.text for item in store.search((1.0, 0.0), tenant_id="tenant", document_id="doc",
                                                   version_id=new_id)] == ["new answer"]
        assert [item.text for item in store.search((1.0, 0.0), tenant_id="other", document_id="doc",
                                                   version_id=old_id)] == ["other tenant"]
    finally:
        client.close()
