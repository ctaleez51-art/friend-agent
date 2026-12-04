"""사진 속 글자 읽기(OCR). 일정표나 공지 사진을 보내면 글자를 읽어 대화 입력창에 넣어 준다.

Python 라이브러리(pytesseract)는 requirements.txt 로 설치되지만, 실제로 글자를 읽는 tesseract 는
운영체제에 따로 설치하는 프로그램이다. 노트북에는 직접 설치하고, 서버에서는 실행 환경(이미지)에 들어 있어야 한다.
"""
import io
import os
import shutil
import subprocess
import tempfile

from app.logs import log

MAX_BYTES = 5 * 1024 * 1024  # 사진 한 장 최대 5MB

# 아이폰 사진(HEIC) 파일은 5~12번째 바이트에 "ftyp" 와 아래 이름 가운데 하나가 적혀 있다.
HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}


class OcrError(Exception):
    pass


def is_heic(data: bytes) -> bool:
    return len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in HEIC_BRANDS


def heic_to_jpeg(data: bytes) -> bytes:
    """아이폰 사진(HEIC)을 일반 사진(JPEG)으로 바꾼다.

    바꾸는 일은 libheif 의 명령줄 프로그램이 한다. tesseract 처럼 운영체제에 따로 설치하는 프로그램이라,
    노트북에는 직접 설치하고 서버에서는 실행 환경(이미지)에 들어 있어야 한다.
    프로그램 이름은 libheif 버전에 따라 heif-dec 또는 heif-convert 이다.
    """
    program = shutil.which("heif-dec") or shutil.which("heif-convert")
    if not program:
        log("ERROR", "libheif 프로그램(heif-dec, heif-convert)을 찾을 수 없습니다. 실행 환경에 libheif 가 설치되어 있지 않습니다.")
        raise OcrError("아이폰 사진(HEIC)을 읽는 프로그램이 서버에 없습니다.")
    with tempfile.TemporaryDirectory() as folder:
        source = os.path.join(folder, "photo.heic")
        target = os.path.join(folder, "photo.jpg")
        with open(source, "wb") as file:
            file.write(data)
        try:
            result = subprocess.run([program, source, target], capture_output=True, timeout=30)
        except subprocess.TimeoutExpired as error:
            log("ERROR", "HEIC 사진 변환이 30초 안에 끝나지 않았습니다.")
            raise OcrError("아이폰 사진(HEIC)을 읽는 데 너무 오래 걸립니다.") from error
        if result.returncode != 0 or not os.path.exists(target):
            log("ERROR", "HEIC 사진 변환 실패", code=result.returncode)
            raise OcrError("아이폰 사진(HEIC)을 읽을 수 없습니다.")
        with open(target, "rb") as file:
            converted = file.read()
    log("INFO", "HEIC 사진 변환", bytes=len(converted))
    return converted


def read_text(data: bytes) -> str:
    import pytesseract
    from PIL import Image, UnidentifiedImageError

    if len(data) > MAX_BYTES:
        raise OcrError("사진이 5MB보다 큽니다.")
    if is_heic(data):
        data = heic_to_jpeg(data)
    try:
        image = Image.open(io.BytesIO(data))
    except UnidentifiedImageError as error:
        raise OcrError("사진 파일을 읽을 수 없습니다.") from error
    try:
        langs = pytesseract.get_languages(config="")
        lang = "kor+eng" if "kor" in langs else "eng"
        if lang == "eng":
            log("WARNING", "tesseract 한국어 데이터가 없어 영어로만 읽습니다.")
        # --psm 6: 사진 전체를 글자 덩어리 하나로 본다. 기본값(자동)은 여백이 많은 공지 사진을 빈 페이지로 읽는 경우가 있다.
        text = pytesseract.image_to_string(image, lang=lang, config="--psm 6")
    except pytesseract.TesseractNotFoundError as error:
        log("ERROR", "tesseract 프로그램을 찾을 수 없습니다. 실행 환경에 tesseract 가 설치되어 있지 않습니다.")
        raise OcrError("사진에서 글자를 읽는 프로그램이 서버에 없습니다.") from error
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    log("INFO", "사진 글자 읽기", lang=lang, chars=len(text))
    return text
