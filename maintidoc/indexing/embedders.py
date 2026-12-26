"""Encodeurs (embeddings) texte et image.

Un embedding transforme un texte ou une image en vecteur de nombres. Deux contenus
proches en sens donnent des vecteurs proches (similarité cosinus élevée).

  - Texte : BGE-M3 (multilingue, très bon en français), via sentence-transformers.
  - Image : CLIP. Les images et les textes sont projetés dans le MÊME espace :
    on peut chercher un schéma avec une question écrite, ou avec une photo.
    Pour des questions en français, on utilise l'encodeur texte CLIP multilingue
    (aligné sur l'encodeur image clip-ViT-B-32).

Mode hors-ligne (repli) : si les modèles ne sont pas installés ou téléchargeables,
on utilise TF-IDF sur n-grammes de caractères. C'est moins « sémantique » mais cela
permet de tester tout le pipeline sans GPU ni Internet. Le mode utilisé est
enregistré dans l'index et affiché dans l'interface : on ne cache jamais le repli.
"""
from __future__ import annotations

import io
import pickle
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
from PIL import Image


def _l2_normalize(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1:
        x = x[None, :]
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return x / norms


# --------------------------------------------------------------------------- #
# Texte
# --------------------------------------------------------------------------- #
class BGEM3TextEmbedder:
    corpus_fitted = False  # modèle pré-entraîné : les vecteurs ne dépendent pas du corpus

    def __init__(self, model_name: str = "BAAI/bge-m3", device: Optional[str] = None) -> None:
        from sentence_transformers import SentenceTransformer

        self.name = model_name
        self.model = SentenceTransformer(model_name, device=device)

    def fit(self, corpus: Sequence[str]) -> None:  # modèle pré-entraîné : rien à apprendre
        pass

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        vecs = self.model.encode(list(texts), normalize_embeddings=True, batch_size=16, show_progress_bar=False)
        return _l2_normalize(vecs)

    def save(self, path: Path) -> None:
        pass


class TfidfTextEmbedder:
    """Repli hors-ligne : TF-IDF sur n-grammes de caractères (robuste aux accents/fautes)."""

    name = "offline-tfidf-char"
    corpus_fitted = True  # le vocabulaire dépend du corpus : tout ré-encoder si le corpus change

    def __init__(self) -> None:
        from sklearn.feature_extraction.text import TfidfVectorizer

        self.vectorizer = TfidfVectorizer(
            analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True, strip_accents="unicode", lowercase=True,
            max_features=4096,  # dimension bornée : compatible pgvector / Qdrant
        )
        self._fitted = False

    def fit(self, corpus: Sequence[str]) -> None:
        self.vectorizer.fit(list(corpus))
        self._fitted = True

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        if not self._fitted:
            raise RuntimeError("TfidfTextEmbedder doit être entraîné (fit) avant encode")
        return _l2_normalize(self.vectorizer.transform(list(texts)).toarray())

    def save(self, path: Path) -> None:
        path.write_bytes(pickle.dumps(self.vectorizer))

    @classmethod
    def load(cls, path: Path) -> "TfidfTextEmbedder":
        obj = cls()
        obj.vectorizer = pickle.loads(path.read_bytes())  # fichier produit par nous-mêmes (index local)
        obj._fitted = True
        return obj


# --------------------------------------------------------------------------- #
# Image
# --------------------------------------------------------------------------- #
class ClipImageEmbedder:
    """CLIP : images et textes dans le même espace vectoriel."""

    corpus_fitted = False

    def __init__(self, image_model: str, text_model: str, device: Optional[str] = None) -> None:
        from sentence_transformers import SentenceTransformer

        self.name = f"{image_model}+{text_model}"
        self.image_model = SentenceTransformer(image_model, device=device)
        self.text_model = SentenceTransformer(text_model, device=device)

    def fit(self, descriptions: Sequence[str]) -> None:
        pass

    def encode_images(self, images: Sequence[bytes], descriptions: Sequence[str]) -> np.ndarray:
        pil = [Image.open(io.BytesIO(b)).convert("RGB") for b in images]
        return _l2_normalize(self.image_model.encode(pil, show_progress_bar=False))

    def encode_text_queries(self, texts: Sequence[str]) -> np.ndarray:
        return _l2_normalize(self.text_model.encode(list(texts), show_progress_bar=False))

    def encode_photo_query(self, photo: bytes, photo_ocr: str = "") -> np.ndarray:
        return self.encode_images([photo], [photo_ocr])

    def save(self, path: Path) -> None:
        pass


class OfflineImageEmbedder:
    """Repli hors-ligne : une figure est représentée par sa légende + son texte OCR.

    Une photo envoyée par l'utilisateur est alors représentée par le texte lu par OCR.
    Ce n'est PAS une vraie recherche visuelle : c'est signalé partout.
    """

    name = "offline-ocr-tfidf"
    corpus_fitted = True

    def __init__(self, text_embedder: TfidfTextEmbedder) -> None:
        self.text = text_embedder

    def fit(self, descriptions: Sequence[str]) -> None:
        pass  # partage le vocabulaire TF-IDF de l'index texte

    def encode_images(self, images: Sequence[bytes], descriptions: Sequence[str]) -> np.ndarray:
        return self.text.encode(descriptions)

    def encode_text_queries(self, texts: Sequence[str]) -> np.ndarray:
        return self.text.encode(texts)

    def encode_photo_query(self, photo: bytes, photo_ocr: str = "") -> np.ndarray:
        return self.text.encode([photo_ocr or ""])

    def save(self, path: Path) -> None:
        pass


# --------------------------------------------------------------------------- #
# Fabrique
# --------------------------------------------------------------------------- #
def models_available() -> bool:
    try:
        import sentence_transformers  # noqa: F401
        return True
    except ImportError:
        return False


def create_embedders(settings, mode: Optional[str] = None):
    """Retourne (text_embedder, image_embedder, mode_effectif, avertissements)."""
    mode = mode or settings.embedding_mode
    warnings: list[str] = []
    if mode in ("auto", "models") and models_available():
        try:
            text = BGEM3TextEmbedder(settings.text_model)
            image = ClipImageEmbedder(settings.clip_image_model, settings.clip_text_model)
            return text, image, "models", warnings
        except Exception as exc:  # modèle non téléchargeable, mémoire insuffisante...
            if mode == "models":
                raise
            warnings.append(f"Modèles d'embedding indisponibles ({exc.__class__.__name__}) : repli hors-ligne.")
    elif mode == "models":
        raise RuntimeError("sentence-transformers n'est pas installé : pip install -r requirements.txt")
    else:
        if mode == "auto":
            warnings.append("sentence-transformers absent : repli hors-ligne TF-IDF (pas de BGE-M3 ni CLIP).")
    text = TfidfTextEmbedder()
    return text, OfflineImageEmbedder(text), "offline", warnings
