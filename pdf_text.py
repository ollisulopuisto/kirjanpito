"""Tekstin ja sanalaatikoiden luku PDF:stä, tarvittaessa OCR:n kautta.

Tekstikerroksellinen PDF luetaan pdfplumberilla, joka antaa jokaiselle
sanalle sijainnin. Sijainti on olennainen: laskuilta haetaan arvo sen
perusteella, mikä lukee otsikon oikealla puolella tai sen alla, eikä
lukujärjestyksessä oleva pelkkä teksti kerro sitä.

Skannattu kuitti on pelkkä kuva eikä siinä ole tekstikerrosta lainkaan.
Silloin sivu rasteroidaan pypdfium2:lla ja luetaan RapidOCR:llä paikallisesti
- mitään pilvipalvelua ei kutsuta. Moottori valittiin mittaamalla: Applen
Vision on nopeampi mutta ei tue suomea, ja se luki suomalaisesta kuitista
IBANin alun FI21 muodossa E121 ja prosenttimerkin g-kirjaimena.

OCR:n riippuvuudet tuodaan vasta käytettäessä, jotta tekstillisten PDF:ien
lukeminen ei vaadi niitä.
"""

import os

# RapidOCR pudottaa välilyöntejä ("Pvm14.03.2026"), joten OCR:n tuottamaan
# tekstiin kohdistuvien hakujen pitää sietää välilyönnin puuttumista.
OCR_DROPS_SPACES = True

# Alle tämän merkkimäärän jäävä sivu tulkitaan kuvaksi eikä tekstiksi.
MIN_TEXT_CHARS = 20

_ocr_engine = None


def _load_ocr_engine():
    """RapidOCR PP-OCRv6:n medium-tasolla.

    Medium luki mitatuissa testeissä rypistyneen kuitin täydellisesti ilman
    esikäsittelyä, small-taso ei. Ero on noin kaksi sekuntia sivulta, mikä ei
    muutaman kymmenen kuitin vuosivauhdilla merkitse mitään.
    """
    global _ocr_engine
    if _ocr_engine is not None:
        return _ocr_engine

    from rapidocr import EngineType, ModelType, OCRVersion, RapidOCR

    _ocr_engine = RapidOCR(
        params={
            "Det.engine_type": EngineType.ONNXRUNTIME,
            "Det.ocr_version": OCRVersion.PPOCRV6,
            "Det.model_type": ModelType.MEDIUM,
            "Rec.engine_type": EngineType.ONNXRUNTIME,
            "Rec.ocr_version": OCRVersion.PPOCRV6,
            "Rec.model_type": ModelType.MEDIUM,
        }
    )
    return _ocr_engine


def words_with_positions(pdf_path):
    """Sanat sijainteineen: x0, x1, top, bottom, text, page.

    Palauttaa tyhjän listan jos sivulla ei ole tekstikerrosta.
    """
    import pdfplumber

    out = []
    with pdfplumber.open(pdf_path) as pdf:
        for page_number, page in enumerate(pdf.pages, start=1):
            for w in page.extract_words(use_text_flow=False, keep_blank_chars=False):
                out.append(
                    {
                        "text": w["text"],
                        "x0": float(w["x0"]),
                        "x1": float(w["x1"]),
                        "top": float(w["top"]),
                        "bottom": float(w["bottom"]),
                        "page": page_number,
                        "width": float(page.width),
                        "height": float(page.height),
                    }
                )
    return out


def embedded_text(pdf_path):
    """PDF:n oma tekstikerros, tai tyhjä merkkijono."""
    import pdfplumber

    parts = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            parts.append(page.extract_text() or "")
    return "\n".join(parts).strip()


def has_text_layer(pdf_path):
    return len(embedded_text(pdf_path)) >= MIN_TEXT_CHARS


def ocr_text(pdf_path, dpi=300, max_pages=5):
    """Rasteroi sivut ja lukee ne paikallisella OCR:llä.

    Ei kutsu mitään verkkopalvelua.
    """
    import pypdfium2

    engine = _load_ocr_engine()
    scale = dpi / 72.0

    lines = []
    doc = pypdfium2.PdfDocument(pdf_path)
    try:
        for index, page in enumerate(doc):
            if index >= max_pages:
                break
            bitmap = page.render(scale=scale)
            image = bitmap.to_pil()
            result = engine(image)
            texts = getattr(result, "txts", None)
            if texts:
                lines.extend(list(texts))
    finally:
        doc.close()
    return "\n".join(lines).strip()


def ocr_words(pdf_path, dpi=300, max_pages=5):
    """OCR:n tunnistamat tekstit sanalaatikoina.

    RapidOCR palauttaa rivikohtaiset laatikot, ei sanakohtaisia. Rivi
    jaetaan sanoiksi jakamalla laatikon leveys merkkimäärän suhteessa. Jako
    on likimääräinen, mutta riittää siihen mihin sijaintia tarvitaan: onko
    arvo otsikon oikealla puolella vai sen alla.

    Ilman tätä skannatusta kuitista haettaisiin kenttiä pelkästä tekstistä,
    eikä "arvo on otsikon alla" -suhdetta voisi ilmaista lainkaan - ja
    suomalaisilla laskuilla arvo on nimenomaan otsikon alla olevassa solussa.
    """
    import pypdfium2

    engine = _load_ocr_engine()
    scale = dpi / 72.0
    out = []

    doc = pypdfium2.PdfDocument(pdf_path)
    try:
        for index, page in enumerate(doc):
            if index >= max_pages:
                break
            page_width = float(page.get_width())
            page_height = float(page.get_height())
            image = page.render(scale=scale).to_pil()
            result = engine(image)

            boxes = getattr(result, "boxes", None)
            texts = getattr(result, "txts", None)
            if boxes is None or texts is None:
                continue

            for box, text in zip(boxes, texts):
                text = (text or "").strip()
                if not text:
                    continue
                xs = [float(p[0]) for p in box]
                ys = [float(p[1]) for p in box]
                # Kuvapisteistä takaisin PDF-pisteiksi.
                x0, x1 = min(xs) / scale, max(xs) / scale
                top, bottom = min(ys) / scale, max(ys) / scale

                parts = text.split()
                span = max(x1 - x0, 1.0)
                total_chars = max(sum(len(p) for p in parts), 1)
                cursor = 0
                for part in parts:
                    start = x0 + span * (cursor / total_chars)
                    cursor += len(part)
                    end = x0 + span * (cursor / total_chars)
                    out.append(
                        {
                            "text": part,
                            "x0": start,
                            "x1": end,
                            "top": top,
                            "bottom": bottom,
                            "page": index + 1,
                            "width": page_width,
                            "height": page_height,
                        }
                    )
    finally:
        doc.close()
    return out


def page_text(pdf_path, allow_ocr=True):
    """Sivun teksti: tekstikerros jos on, muuten OCR.

    Palauttaa (teksti, lähde) missä lähde on "text" tai "ocr".
    """
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")

    text = embedded_text(pdf_path)
    if len(text) >= MIN_TEXT_CHARS:
        return text, "text"
    if not allow_ocr:
        return text, "text"
    return ocr_text(pdf_path), "ocr"
