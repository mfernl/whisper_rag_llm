from app.config import get_embeddings_cache_dir
from sentence_transformers import SentenceTransformer


def load_embedding_model():
    return SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2", device="cpu", cache_folder=get_embeddings_cache_dir())

def embed_texts(embedder,texts):
    return embedder.encode(texts, batch_size=32, normalize_embeddings=True)