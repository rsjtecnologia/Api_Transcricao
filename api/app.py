# --- IMPORTS EXISTENTES ---
from flask import Flask, request, jsonify, send_from_directory, send_file
from werkzeug.utils import secure_filename
from werkzeug.security import check_password_hash, generate_password_hash
import os
from dotenv import load_dotenv
import time
import ffmpeg
import logging
from whisper import load_model
from flask_cors import CORS 
from flask_swagger_ui import get_swaggerui_blueprint
import yt_dlp
import warnings 
import re 
import unicodedata
import uuid
import tempfile
import hmac
import jwt
from PIL import Image  # <-- Já está aqui! (não precisa duplicar)
import pdfplumber
from pdf2image import convert_from_path
import easyocr
from docx import Document
import threading
from datetime import datetime, timedelta, timezone
import numpy as np  # Adicione este! Necessário para o EasyOCR

# --- NOVOS IMPORTS PARA QR CODE (adicione aqui) ---
from io import BytesIO
import qrcode
import zipfile

from utils.cnpj_utils import (
    gerar_cnpj_alfanumerico,
    validar_cnpj,
    calcular_dv,
    alphanum_to_numeric_expanded,
    numeric_to_alphanum
)

load_dotenv(
    dotenv_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
    override=True,
)
configured_owner_password = os.environ.pop("API_OWNER_PASSWORD", "")
if configured_owner_password:
    os.environ["API_OWNER_PASSWORD_HASH"] = generate_password_hash(configured_owner_password)


# Inicializa o leitor EasyOCR (carrega uma vez, fora da rota)
reader = easyocr.Reader(['pt'], verbose=True)  # Mostra progresso do download # Use ['en'] se for inglês, ['pt','en'] se for multilíngue

# ==============================================================================
# CONFIGURAÇÕES GERAIS
# ==============================================================================

# Configuração do intervalo de expurgo (em dias)
CLEANUP_INTERVAL_DAYS = 7 # Define 0 para limpeza imediata ou X dias para manter arquivos

# Suprime o aviso específico sobre FP16 do Whisper
warnings.filterwarnings(
    "ignore", message="FP16 is not supported on CPU; using FP32 instead"
)

# Configuração de logs
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# Configurações de pastas e limites de upload
UPLOAD_FOLDER = "videos"
AUDIO_FOLDER = "audios"
OUTPUT_FOLDER = "saida"
IMAGES_FOLDER = "images"
PDFS_FOLDER = "pdfs"
DOCS_FOLDER = "docs"
MAX_UPLOAD_SIZE = 5000 * 1024 * 1024 # Limite de 5 GB
ALLOWED_EXTENSIONS = {"mp4", "mkv", "avi", "mov"} 

# Cria as pastas se elas não existirem
for folder in [UPLOAD_FOLDER, AUDIO_FOLDER, OUTPUT_FOLDER, IMAGES_FOLDER, PDFS_FOLDER, DOCS_FOLDER]:
    os.makedirs(folder, exist_ok=True)

# Carrega o modelo Whisper
try:
    model = load_model("small")
    logging.info("Modelo Whisper 'small' carregado com sucesso.")
except Exception as e:
    logging.error(f"ERRO CRÍTICO: Não foi possível carregar o modelo Whisper. As funções de transcrição não funcionarão. Detalhes: {e}")
    model = None

social_model = None
social_model_lock = threading.Lock()

def get_social_model():
    global social_model
    if social_model is None:
        with social_model_lock:
            if social_model is None:
                logging.info("Carregando modelo Whisper 'base' para vídeos do YouTube/Facebook.")
                social_model = load_model("base")
                logging.info("Modelo Whisper 'base' carregado.")
    return social_model

app = Flask(__name__)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["AUDIO_FOLDER"] = AUDIO_FOLDER
app.config["OUTPUT_FOLDER"] = OUTPUT_FOLDER
app.config["IMAGES_FOLDER"] = IMAGES_FOLDER
app.config["PDFS_FOLDER"] = PDFS_FOLDER
app.config["DOCS_FOLDER"] = DOCS_FOLDER
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_SIZE 

JWT_ISSUER = "api-transcricao"
JWT_EXPIRATION_MINUTES = 30

@app.before_request
def require_jwt_for_api():
    if (
        request.method == "OPTIONS"
        or request.path == "/auth/login"
        or request.path == "/static/swagger.json"
        or request.path == "/swagger"
        or request.path.startswith("/swagger/")
    ):
        return None

    owner_email = os.environ.get("API_OWNER_EMAIL", "").strip().lower()
    jwt_secret = os.environ.get("API_JWT_SECRET", "")
    if not owner_email or len(jwt_secret.encode("utf-8")) < 32:
        logging.error("Autenticação não configurada: API_OWNER_EMAIL e uma API_JWT_SECRET com ao menos 32 bytes são obrigatórias.")
        return jsonify({"error": "Autenticação não configurada no servidor."}), 503

    authorization = request.headers.get("Authorization", "").strip()
    if not authorization:
        return jsonify({"error": "Token JWT obrigatório no cabeçalho Authorization."}), 401

    scheme, separator, credentials = authorization.partition(" ")
    if separator:
        if scheme.lower() != "bearer":
            return jsonify({"error": "Use o token JWT puro ou o esquema Bearer."}), 401
        token = credentials.strip()
    else:
        token = authorization

    if not token:
        return jsonify({"error": "Token JWT obrigatório no cabeçalho Authorization."}), 401

    try:
        claims = jwt.decode(
            token.strip(),
            jwt_secret,
            algorithms=["HS256"],
            issuer=JWT_ISSUER,
            options={"require": ["exp", "iat", "iss", "sub"]},
        )
    except jwt.ExpiredSignatureError:
        return jsonify({"error": "Token expirado. Faça login novamente."}), 401
    except jwt.InvalidTokenError:
        return jsonify({"error": "Token inválido."}), 401

    if not hmac.compare_digest(str(claims.get("sub", "")).lower(), owner_email):
        return jsonify({"error": "Token não autorizado para este usuário."}), 403
    return None

@app.route("/auth/login", methods=["POST"])
def auth_login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Envie um JSON com email e password."}), 400

    email = data.get("email")
    password = data.get("password")
    if not isinstance(email, str) or not isinstance(password, str) or not email or not password:
        return jsonify({"error": "Os campos email e password são obrigatórios."}), 400

    owner_email = os.environ.get("API_OWNER_EMAIL", "").strip().lower()
    password_hash = os.environ.get("API_OWNER_PASSWORD_HASH", "")
    jwt_secret = os.environ.get("API_JWT_SECRET", "")
    if not owner_email or not password_hash or len(jwt_secret.encode("utf-8")) < 32:
        logging.error(
            "Login indisponível: configure API_OWNER_EMAIL, API_OWNER_PASSWORD_HASH e API_JWT_SECRET com ao menos 32 bytes."
        )
        return jsonify({"error": "Autenticação não configurada no servidor."}), 503

    try:
        password_valid = check_password_hash(password_hash, password)
    except (ValueError, TypeError):
        logging.error("API_OWNER_PASSWORD_HASH não contém um hash de senha válido.")
        return jsonify({"error": "Autenticação não configurada corretamente no servidor."}), 503

    email_valid = hmac.compare_digest(email.strip().lower(), owner_email)
    if not email_valid or not password_valid:
        return jsonify({"error": "Credenciais inválidas."}), 401

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=JWT_EXPIRATION_MINUTES)
    token = jwt.encode(
        {
            "sub": owner_email,
            "iss": JWT_ISSUER,
            "iat": now,
            "exp": expires_at,
        },
        jwt_secret,
        algorithm="HS256",
    )
    return jsonify({
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": JWT_EXPIRATION_MINUTES * 60,
    }), 200

# Habilita o CORS
CORS(app) 

# Inicializa o leitor EasyOCR (português)
try:
    reader = easyocr.Reader(["pt"], verbose=False) 
    logging.info("Leitor EasyOCR (pt) carregado com sucesso.")
except Exception as e:
    logging.error(f"AVISO: Erro ao carregar EasyOCR. Funções de extração de imagem não funcionarão. Detalhes: {e}")
    reader = None

# ==============================================================================
# FUNÇÕES DE UTILIDADE
# ==============================================================================
def convert_to_mp3_tovideo(input_path: str, output_path: str):
    """Converte qualquer arquivo de áudio (especialmente .wav) para MP3 usando FFmpeg."""
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Arquivo de entrada não encontrado: {input_path}")

    started_at = time.time()
    logging.info(f"Iniciando conversão de {input_path} para {output_path}")
    try:
        (
            ffmpeg.input(input_path)
            .output(output_path, format="mp3", audio_bitrate="192k")
            .run(overwrite_output=True, capture_stdout=True, capture_stderr=True)
        )
        logging.info("Áudio convertido para MP3: %s (%.1fs)", output_path, time.time() - started_at)
    except ffmpeg.Error as e:
        error_details = e.stderr.decode() if e.stderr else "Detalhes não disponíveis."
        logging.error(f"Erro ao converter áudio para MP3 com FFmpeg: {error_details}")
        raise ValueError(f"Falha na conversão para MP3: {error_details}")
    
def convert_to_mp3(input_path: str, output_path: str):
    """Converte qualquer formato de áudio para MP3 usando FFmpeg."""
    try:
        (
            ffmpeg
            .input(input_path)
            .output(output_path, format="mp3", audio_bitrate="192k")
            .run(overwrite_output=True, capture_stdout=True, capture_stderr=True)
        )
        logging.info(f"Áudio convertido para MP3: {output_path}")
    except ffmpeg.Error as e:
        error_details = e.stderr.decode() if e.stderr else "Detalhes não disponíveis."
        logging.error(f"Erro ao converter áudio para MP3: {error_details}")
        raise ValueError(f"Falha na conversão para MP3: {error_details}")

# --- GERADOR DE QR CODE COM LOGO CENTRAL E FUNDO TRANSPARENTE ---
def gerar_qr_buffer(dado: str, logo_input = "assets/logo_qr.png", box_size: int = 10, border: int = 4, logo_ratio: float = 0.2) -> BytesIO:
    """
    Gera um QR Code com logo centralizado.
    'logo_input' pode ser:
        - Caminho de arquivo (str): "assets/logo_qr.png"
        - Objeto FileStorage (Flask), BytesIO ou qualquer objeto com .read()
        - Imagem PIL.Image.Image
    """
    # Carregar o logo
    if isinstance(logo_input, str):
        if not os.path.exists(logo_input):
            raise FileNotFoundError(f"Logo não encontrado: {logo_input}")
        logo = Image.open(logo_input).convert("RGBA")
    elif hasattr(logo_input, 'save') or hasattr(logo_input, 'read'):
        logo = Image.open(logo_input).convert("RGBA")
    elif isinstance(logo_input, Image.Image):
        logo = logo_input.convert("RGBA")
    else:
        raise ValueError("Tipo de logo inválido.")

    # Criar QR Code com fundo transparente
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=box_size,
        border=border,
    )
    qr.add_data(dado)
    qr.make(fit=True)
    img_qr = qr.make_image(fill_color=(0, 0, 0, 255), back_color=(255, 255, 255, 0)).convert("RGBA")

    # Redimensionar logo
    qr_width, qr_height = img_qr.size
    logo_size = int(qr_width * logo_ratio)
    logo = logo.resize((logo_size, logo_size), Image.Resampling.LANCZOS)
    pos = ((qr_width - logo_size) // 2, (qr_height - logo_size) // 2)

    # Compor imagem final
    combined = Image.new("RGBA", img_qr.size)
    combined.paste(img_qr, (0, 0))
    combined.paste(logo, pos, logo)

    # Salvar em buffer
    buffer = BytesIO()
    combined.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer

# --- CALCULADORA DE CRC16-XMODEM (Python Puro) ---
def calcular_crc16(payload: str) -> str:
    """
    Calcula o CRC16-XMODEM do payload Pix.
    Implementação 100% em Python, sem necessidade de bibliotecas externas.
    """
    crc = 0x0000
    polynomial = 0x1021

    for char in payload:
        crc ^= ord(char) << 8
        for _ in range(8):
            if (crc & 0x8000):
                crc = (crc << 1) ^ polynomial
            else:
                crc <<= 1
            crc &= 0xFFFF

    return format(crc, '04X')

# --- GERADOR DE PAYLOAD PIX (BR CODE) ---
def gerar_payload_pix(chave_pix: str, nome_recebedor: str, cidade_recebedor: str, txid: str = "") -> str:
    """
    Gera um payload Pix (BR Code) para chave (email, CPF, telefone).
    Método estático (sem valor fixo).
    """
    # Limita campos conforme especificação Pix
    if len(nome_recebedor) > 25:
        nome_recebedor = nome_recebedor[:25]
    if len(cidade_recebedor) > 15:
        cidade_recebedor = cidade_recebedor[:15]

    # GUI + Chave PIX
    gui = "br.gov.bcb.pix"
    chave_field = f"01{len(chave_pix):02d}{chave_pix}"
    merchant_account = f"26{len(gui) + len(chave_field) + 4:02d}000{len(gui):02d}{gui}{chave_field}"

    # Campos obrigatórios
    mcc = "52040000"
    currency = "5303986"
    country = "5802BR"
    name = f"59{len(nome_recebedor):02d}{nome_recebedor}"
    city = f"60{len(cidade_recebedor):02d}{cidade_recebedor}"

    # TXID opcional
    additional = ""
    if txid and len(txid) <= 25:
        additional = f"05{len(txid):02d}{txid}"
        additional = f"62{len(additional):02d}{additional}"

    # Monta payload sem CRC
    payload_parts = [
        "000201",  # Versão
        "010112",  # Método estático
        merchant_account,
        mcc,
        currency,
        country,
        name,
        city,
        additional,
        "6304"     # Placeholder CRC
    ]
    payload = "".join(payload_parts)

    # Calcula CRC16
    crc = calcular_crc16(payload)
    return payload + crc

def validar_email(email: str) -> bool:
    regex = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
    return re.match(regex, email) is not None

def sanitize_filename(filename):
    """Remove ou substitui caracteres inválidos para nomes de arquivos."""
    sanitized = re.sub(r"[^\w\s\-\.]", "", filename)
    sanitized = re.sub(r"[\s]+", "_", sanitized).strip("_")
    return sanitized[:100]

def make_short_filename(title):
    """Gera um identificador curto, ASCII e único a partir das iniciais do título."""
    normalized_title = unicodedata.normalize("NFKD", title)
    ascii_title = normalized_title.encode("ascii", "ignore").decode("ascii")
    words = re.findall(r"[A-Za-z0-9]+", ascii_title)
    initials = "".join(word[0] for word in words)[:16].upper()
    if not initials:
        initials = "VIDEO"
    return f"{initials}_{uuid.uuid4().hex[:8]}"

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

def parse_form_flag(form, name, default):
    value = form.get(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"true", "1", "yes", "on"}:
        return True
    if normalized in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"Campo '{name}' deve ser true ou false.")

def extract_audio(input_path, audio_path, apply_filters=True):
    """Converte qualquer arquivo de mídia (vídeo ou áudio) para o formato WAV otimizado para Whisper."""
    started_at = time.time()
    try:
        audio_stream = ffmpeg.input(input_path)
        if apply_filters:
            audio_stream = audio_stream.filter("afftdn", nr=12).filter("loudnorm")
        (
            audio_stream
            .output(audio_path, format="wav", acodec="pcm_s16le", ac=1, ar="16k")
            .run(overwrite_output=True, capture_stdout=True, capture_stderr=True)
        )
        logging.info(
            "Áudio extraído/convertido: %s (%.1fs; filtros de áudio: %s)",
            audio_path,
            time.time() - started_at,
            "ativados" if apply_filters else "desativados para acelerar",
        )
    except ffmpeg.Error as e:
        error_details = e.stderr.decode() if e.stderr else "Detalhes não disponíveis."
        logging.error(f"Erro ao extrair áudio: {error_details}")
        raise ValueError(f"Erro ao processar o áudio com FFmpeg. Detalhes: {error_details}")

def extract_audio_and_mp3(input_path, audio_wav_path, audio_mp3_path, include_wav=True, include_mp3=True):
    """Gera somente os formatos de áudio solicitados, em uma leitura do vídeo."""
    if not include_wav and not include_mp3:
        raise ValueError("É necessário selecionar WAV ou MP3 para extrair áudio.")

    started_at = time.time()
    try:
        audio_stream = ffmpeg.input(input_path).audio
        outputs = []
        if include_wav:
            outputs.append(ffmpeg.output(
                audio_stream,
                audio_wav_path,
                format="wav",
                acodec="pcm_s16le",
                ac=1,
                ar="16k",
            ))
        if include_mp3:
            outputs.append(ffmpeg.output(
                audio_stream,
                audio_mp3_path,
                format="mp3",
                acodec="libmp3lame",
                audio_bitrate="192k",
            ))
        output_stream = ffmpeg.merge_outputs(*outputs) if len(outputs) > 1 else outputs[0]
        output_stream.run(
            overwrite_output=True,
            capture_stdout=True,
            capture_stderr=True,
        )
        logging.info(
            "Extração de áudio concluída em %.1fs (WAV: %s; MP3: %s)",
            time.time() - started_at,
            "sim" if include_wav else "não",
            "sim" if include_mp3 else "não",
        )
    except ffmpeg.Error as e:
        error_details = e.stderr.decode("utf-8", errors="replace") if e.stderr else "Detalhes não disponíveis."
        logging.error(f"Erro ao extrair WAV e MP3: {error_details}")
        raise ValueError(f"Erro ao extrair WAV/MP3 com FFmpeg: {error_details}")

def transcribe_audio_in_chunks(audio_path, transcription_model, language="pt", chunk_seconds=300):
    """Transcreve blocos para evitar carregar áudios longos inteiros na memória."""
    started_at = time.time()
    with tempfile.TemporaryDirectory(prefix="whisper_chunks_") as temp_dir:
        chunk_pattern = os.path.join(temp_dir, "chunk_%04d.wav")
        try:
            (
                ffmpeg.input(audio_path)
                .output(
                    chunk_pattern,
                    format="segment",
                    segment_time=chunk_seconds,
                    reset_timestamps=1,
                    acodec="copy",
                )
                .run(overwrite_output=True, capture_stdout=True, capture_stderr=True)
            )
        except ffmpeg.Error as e:
            error_details = e.stderr.decode("utf-8", errors="replace") if e.stderr else "Detalhes não disponíveis."
            logging.error("Erro ao dividir o áudio para transcrição: %s", error_details)
            raise ValueError(f"Falha ao dividir o áudio para transcrição: {error_details}")

        chunks = sorted(
            os.path.join(temp_dir, filename)
            for filename in os.listdir(temp_dir)
            if filename.lower().endswith(".wav")
        )
        if not chunks:
            raise ValueError("FFmpeg não gerou blocos de áudio para transcrição.")

        transcript_parts = []
        for index, chunk_path in enumerate(chunks, start=1):
            chunk_started_at = time.time()
            logging.info("Transcrevendo bloco %d/%d com Whisper.", index, len(chunks))
            result = transcription_model.transcribe(
                chunk_path,
                language=language,
                fp16=False,
            )
            transcript_parts.append(result["text"].strip())
            logging.info(
                "Bloco %d/%d concluído em %.1fs (%.1fs totais).",
                index,
                len(chunks),
                time.time() - chunk_started_at,
                time.time() - started_at,
            )

    return " ".join(part for part in transcript_parts if part)

def compress_video(input_path, output_path):
    """Compacta o MP4 antes de extrair áudio ou iniciar a transcrição."""
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Arquivo de vídeo não encontrado: {input_path}")

    try:
        probe = ffmpeg.probe(input_path)
        duration = float(probe.get("format", {}).get("duration", 0))
        if duration <= 0:
            duration = None
    except ffmpeg.Error:
        duration = None

    input_size = os.path.getsize(input_path)
    started_at = time.time()
    logging.info(
        "Iniciando compactação do vídeo: %s (%.2f MB)",
        input_path,
        input_size / (1024 * 1024),
    )

    stderr_chunks = []

    try:
        process = (
            ffmpeg.input(input_path)
            .output(
                output_path,
                format="mp4",
                vcodec="libx264",
                acodec="aac",
                crf=30,
                preset="veryfast",
                vf=r"scale=min(1280\,iw):-2",
                audio_bitrate="96k",
                movflags="faststart",
            )
            .global_args("-progress", "pipe:1", "-nostats", "-loglevel", "error")
            .run_async(
                pipe_stdout=True,
                pipe_stderr=True,
                overwrite_output=True,
            )
        )

        def capture_stderr():
            for chunk in iter(lambda: process.stderr.read(4096), b""):
                stderr_chunks.append(chunk)

        stderr_thread = threading.Thread(target=capture_stderr, daemon=True)
        stderr_thread.start()

        progress_values = {}
        last_logged_percent = 0
        last_unknown_duration_log = started_at
        for raw_line in iter(process.stdout.readline, b""):
            line = raw_line.decode("utf-8", errors="replace").strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            progress_values[key] = value

            if key != "progress":
                continue

            out_time = progress_values.get("out_time", "00:00:00.000000")
            try:
                hours, minutes, seconds = out_time.split(":")
                encoded_seconds = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            except (TypeError, ValueError):
                encoded_seconds = 0

            elapsed = time.time() - started_at
            if duration:
                percent = 100 if value == "end" else min(100, int(encoded_seconds * 100 / duration))
                if percent >= last_logged_percent + 5 or value == "end":
                    eta = (
                        int(elapsed * (100 - percent) / percent)
                        if percent > 0 and percent < 100
                        else 0
                    )
                    logging.info(
                        "Compactação: %d%% (%s / %.1fs), tempo restante estimado: %ds",
                        percent,
                        out_time,
                        duration,
                        eta,
                    )
                    last_logged_percent = percent
            elif value == "end":
                logging.info("Compactação finalizada após %.0fs; duração total indisponível para calcular percentual.", elapsed)
                last_unknown_duration_log = elapsed
            elif elapsed - last_unknown_duration_log >= 30:
                logging.info(
                    "Compactação em andamento: %s processados (%.0fs decorridos; duração total indisponível para calcular percentual).",
                    out_time,
                    elapsed,
                )
                last_unknown_duration_log = elapsed

            progress_values.clear()

        return_code = process.wait()
        stderr_thread.join()
        if return_code != 0:
            error_details = b"".join(stderr_chunks).decode("utf-8", errors="replace")
            logging.error("Erro ao compactar vídeo com FFmpeg: %s", error_details)
            raise ValueError(f"Falha ao compactar o vídeo: {error_details or 'FFmpeg encerrou com erro.'}")

        if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
            raise ValueError("FFmpeg não criou um arquivo MP4 compactado.")

        output_size = os.path.getsize(output_path)
        reduction = (1 - output_size / input_size) * 100 if input_size else 0
        logging.info(
            "Compactação concluída: %s (%.2f MB; redução de %.1f%%) em %.1fs",
            output_path,
            output_size / (1024 * 1024),
            reduction,
            time.time() - started_at,
        )
    except ffmpeg.Error as e:
        error_details = e.stderr.decode("utf-8", errors="replace") if e.stderr else "Detalhes não disponíveis."
        logging.error(f"Erro ao iniciar compactação com FFmpeg: {error_details}")
        raise ValueError(f"Falha ao compactar o vídeo: {error_details}")

def _save_and_transcribe(audio_path, output_text_path):
    """Função interna para realizar a transcrição e salvar o texto."""
    start_time = time.time()
    result = model.transcribe(audio_path, language="pt")
    processing_time = round(time.time() - start_time, 2)
    
    with open(output_text_path, "w", encoding="utf-8") as f:
        f.write(result["text"])
        
    return result["text"], processing_time

# Nova função auxiliar para extração de Lives
def process_youtube_live(youtube_url, duration_seconds, cookies_path=None):
    if not model:
        raise Exception("Modelo Whisper não carregado.")
        
    ydl_info_opts = {
        "quiet": True, "no_warnings": True, "extract_flat": False,
        "cookiefile": cookies_path if cookies_path else None
    }
    with yt_dlp.YoutubeDL(ydl_info_opts) as ydl:
        info = ydl.extract_info(youtube_url, download=False)
        title = info.get("title", "youtube_live")
        
    sanitized_title = sanitize_filename(title)
    # Garante um nome de arquivo único para a gravação da live
    unique_id = datetime.now().strftime('%Y%m%d_%H%M%S')
    audio_output_filename = f"{sanitized_title}_{unique_id}"
    audio_path_template = os.path.join(app.config["AUDIO_FOLDER"], audio_output_filename)
    audio_output_final = f"{audio_path_template}.m4a" 
    output_text_path = os.path.join(app.config["OUTPUT_FOLDER"], f"{audio_output_filename}.txt")
    wav_path = os.path.join(app.config["AUDIO_FOLDER"], f"{audio_output_filename}.wav")


    # Opções do yt-dlp para LIVE
    ydl_opts = {
        "format": "bestaudio/best", 
        "outtmpl": audio_path_template, 
        "quiet": True, 
        "noplaylist": True,
        "retries": 10, "fragment_retries": 10, "socket_timeout": 60,
        "live_from_start": True, 
        "download_sections": f"*{duration_seconds}", # Grava apenas os primeiros X segundos
        "concurrent_fragment_downloads": 5, 
        "http_headers": {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"},
    }
    if cookies_path:
        ydl_opts["cookiefile"] = cookies_path

    # Baixar o áudio do Live
    logging.info(f"Iniciando gravação de {duration_seconds} segundos da live: {youtube_url}")
    start_download = time.time()
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([youtube_url])
    end_download = time.time()
    download_time = round(end_download - start_download, 2)
    
    if not os.path.exists(audio_output_final):
        raise FileNotFoundError("Falha na gravação do áudio da Live. Verifique se a URL está ativa.")
    
    # Extrair Áudio (m4a -> wav) e Transcrever
    extract_audio(audio_output_final, wav_path)
    transcription, processing_time = _save_and_transcribe(wav_path, output_text_path)

    logging.info(f"Transcrição da Live concluída em {processing_time}s. Download levou {download_time}s.")

    return {
        "filename": os.path.basename(audio_output_final),
        "transcription": transcription,
        "recording_duration_seconds": duration_seconds,
        "download_time_seconds": download_time,
        "transcription_time_seconds": processing_time,
    }

def get_social_output_request(data):
    output_flags = ("mp4", "mp3", "transcription")
    if any(flag in data for flag in output_flags):
        return {flag: data.get(flag, False) for flag in output_flags}
    return data.get("outputs")

def process_social_video(video_url, platform, cookies_path=None, outputs=None):
    supported_outputs = {"mp4", "mp3", "transcription"}
    if outputs is None:
        outputs = supported_outputs
    elif isinstance(outputs, dict):
        if set(outputs) != supported_outputs or any(type(value) is not bool for value in outputs.values()):
            return {
                "error": "As flags mp4, mp3 e transcription devem ser booleanos true/false.",
                "status_code": 400,
            }
        outputs = {name for name, enabled in outputs.items() if enabled}
        if not outputs:
            return {"error": "Selecione ao menos uma saída com valor true.", "status_code": 400}
    elif not isinstance(outputs, list) or not outputs:
        return {"error": "'outputs' deve ser uma lista não vazia com mp4, mp3 e/ou transcription.", "status_code": 400}
    elif any(not isinstance(output, str) for output in outputs) or not set(outputs).issubset(supported_outputs):
        return {"error": "Saídas inválidas. Use somente mp4, mp3 e/ou transcription.", "status_code": 400}
    else:
        outputs = set(outputs)

    transcription_model = None
    if "transcription" in outputs:
        try:
            transcription_model = get_social_model()
        except Exception as e:
            logging.error(f"Não foi possível carregar o modelo Whisper 'base': {e}")
            return {"error": "Não foi possível carregar o modelo Whisper para transcrição."}

    try:
        ydl_info_opts = {"quiet": True, "no_warnings": True, "extract_flat": False}
        if cookies_path:
            ydl_info_opts["cookiefile"] = cookies_path
        with yt_dlp.YoutubeDL(ydl_info_opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
            title = info.get("title") or f"{platform}_video"
    except Exception as e:
        logging.error(f"Erro ao extrair informações do vídeo {platform}: {e}")
        return {"error": "Não foi possível obter informações do vídeo. Verifique a URL ou se há restrições de acesso."}

    base_name = make_short_filename(title)
    video_path_template = os.path.join(app.config["UPLOAD_FOLDER"], base_name)
    downloaded_file = None
    compressed_file = os.path.join(app.config["UPLOAD_FOLDER"], f"{base_name}_compactado.mp4")
    audio_wav_path = os.path.join(app.config["AUDIO_FOLDER"], f"{base_name}.wav")
    audio_mp3_path = os.path.join(app.config["AUDIO_FOLDER"], f"{base_name}.mp3")
    output_text_path = os.path.join(app.config["OUTPUT_FOLDER"], f"{base_name}.txt")

    ydl_opts = {
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "outtmpl": video_path_template,
        "quiet": True,
        "no_warnings": True,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "retries": 5,
        "fragment_retries": 10,
        "socket_timeout": 60,
        "http_headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        },
    }
    if cookies_path:
        ydl_opts["cookiefile"] = cookies_path

    downloaded_file = None
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(video_url, download=True)
            downloaded_file = ydl.prepare_filename(info)
    except yt_dlp.utils.DownloadError as de:
        logging.error(f"[yt-dlp] Erro ao baixar: {de}")
        return {"error": f"Falha ao baixar o vídeo: {str(de)}"}
    except Exception as e:
        logging.error(f"Erro inesperado no download: {e}", exc_info=True)
        return {"error": "Erro inesperado durante o download."}

    if not downloaded_file or not os.path.exists(downloaded_file):
        for file in os.listdir(app.config["UPLOAD_FOLDER"]):
            if file.startswith(base_name):
                downloaded_file = os.path.join(app.config["UPLOAD_FOLDER"], file)
                break
        if not downloaded_file or not os.path.exists(downloaded_file):
            return {"error": "Arquivo baixado não encontrado."}

    try:
        if os.path.splitext(downloaded_file)[1].lower() == ".mp4" and os.path.abspath(downloaded_file) == os.path.abspath(compressed_file):
            raise ValueError("Destino de compactação inválido.")
        compress_video(downloaded_file, compressed_file)
    except Exception as e:
        logging.error(f"Erro ao compactar vídeo: {e}")
        return {"error": "Falha ao compactar o vídeo antes da extração."}

    needs_wav = "transcription" in outputs
    needs_mp3 = "mp3" in outputs
    if needs_wav or needs_mp3:
        try:
            extract_audio_and_mp3(
                compressed_file,
                audio_wav_path,
                audio_mp3_path,
                include_wav=needs_wav,
                include_mp3=needs_mp3,
            )
        except Exception as e:
            logging.error(f"Erro ao extrair áudio: {e}")
            return {"error": "Falha ao extrair áudio do vídeo."}

    if needs_wav:
        transcription_started_at = time.time()
        logging.info("Iniciando transcrição com o modelo Whisper 'base'.")
        try:
            transcription = transcribe_audio_in_chunks(
                audio_wav_path,
                transcription_model,
                language="pt",
            )
            logging.info("Transcrição concluída em %.1fs.", time.time() - transcription_started_at)
        except Exception as e:
            logging.error(f"Erro na transcrição: {e}")
            return {"error": "Erro ao transcrever o áudio."}

        try:
            with open(output_text_path, "w", encoding="utf-8") as f:
                f.write(transcription)
        except Exception as e:
            logging.error(f"Erro ao salvar transcrição: {e}")
            return {"error": "Falha ao salvar a transcrição."}

    try:
        zip_buffer = BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            if "mp4" in outputs:
                zf.write(compressed_file, arcname=f"{base_name}.mp4")
            if needs_mp3:
                zf.write(audio_mp3_path, arcname=f"{base_name}.mp3")
            if needs_wav:
                zf.write(output_text_path, arcname=f"{base_name}.txt")
        zip_buffer.seek(0)
    except Exception as e:
        logging.error(f"Erro ao criar ZIP: {e}")
        return {"error": "Falha ao gerar o pacote ZIP."}

    temp_files = [downloaded_file, compressed_file, audio_wav_path, audio_mp3_path, output_text_path]
    for path in temp_files:
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception as e:
            logging.warning(f"Não foi possível remover {path}: {e}")

    return {
        "zip_buffer": zip_buffer,
        "filename": f"{base_name}_pacote.zip"
    }

def process_youtube_video(youtube_url, cookies_path=None, is_public=True, outputs=None):
    return process_social_video(youtube_url, "youtube", cookies_path=cookies_path, outputs=outputs)
    
# ==============================================================================
# ENDPOINTS DE VÍDEO E ÁUDIO (TRANSCRIÇÃO)
# ==============================================================================
# Endpoint 1: Upload de vídeo local
@app.route("/upload", methods=["POST"])
def upload_video():
    if "file" not in request.files:
        return jsonify({"error": "Nenhum arquivo enviado."}), 400
    file = request.files["file"]
    if file.filename == "":
        return jsonify({"error": "Nome de arquivo inválido."}), 400
    if not allowed_file(file.filename):
        return jsonify({"error": "Formato de arquivo não suportado. Use MP4, MKV, AVI ou MOV."}), 415
    try:
        include_video = parse_form_flag(request.form, "mp4", True)
        include_mp3 = parse_form_flag(request.form, "mp3", True)
        include_transcription = parse_form_flag(request.form, "transcription", True)
        compress_uploaded_video = parse_form_flag(request.form, "compress_video", False)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    if not any((include_video, include_mp3, include_transcription)):
        return jsonify({"error": "Selecione ao menos uma saída: mp4, mp3 ou transcription."}), 400
    if include_transcription and not model:
        return jsonify({"error": "Erro interno: Modelo de transcrição não carregado."}), 500

    original_filename = secure_filename(file.filename)
    if not original_filename:
        return jsonify({"error": "Nome de arquivo inválido."}), 400
    original_extension = os.path.splitext(original_filename)[1].lower()
    base_name = make_short_filename(os.path.splitext(original_filename)[0])
    source_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{base_name}_original{original_extension}")
    compressed_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{base_name}_compactado.mp4")
    wav_path = os.path.join(app.config["AUDIO_FOLDER"], f"{base_name}.wav")
    mp3_path = os.path.join(app.config["AUDIO_FOLDER"], f"{base_name}.mp3")
    text_path = os.path.join(app.config["OUTPUT_FOLDER"], f"{base_name}.txt")
    temp_files = [source_path, compressed_path, wav_path, mp3_path, text_path]

    try:
        file.save(source_path)
        logging.info("Arquivo recebido para processamento: %s", original_filename)

        processing_video_path = source_path
        if compress_uploaded_video:
            compress_video(source_path, compressed_path)
            processing_video_path = compressed_path

        if include_mp3 or include_transcription:
            extract_audio_and_mp3(
                processing_video_path,
                wav_path,
                mp3_path,
                include_wav=include_transcription,
                include_mp3=include_mp3,
            )

        if include_transcription:
            transcription_started_at = time.time()
            transcription = transcribe_audio_in_chunks(wav_path, model, language="pt")
            logging.info(
                "Transcrição do upload concluída em %.1fs.",
                time.time() - transcription_started_at,
            )
            with open(text_path, "w", encoding="utf-8") as text_file:
                text_file.write(transcription)

        zip_buffer = BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            if include_video:
                if compress_uploaded_video:
                    archive.write(compressed_path, arcname=f"{base_name}.mp4")
                else:
                    archive.write(source_path, arcname=f"{base_name}{original_extension}")
            if include_mp3:
                archive.write(mp3_path, arcname=f"{base_name}.mp3")
            if include_transcription:
                archive.write(text_path, arcname=f"{base_name}.txt")
        zip_buffer.seek(0)
    except Exception as e:
        logging.error("Erro ao processar o vídeo enviado: %s", e, exc_info=True)
        return jsonify({"error": f"Erro interno ao processar o vídeo: {str(e)}"}), 500
    finally:
        for path in temp_files:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError as e:
                logging.warning("Não foi possível remover o arquivo temporário %s: %s", path, e)

    return send_file(
        zip_buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"{base_name}_pacote.zip",
    )
    
# ==============================================================================
# Endpoint 2: YouTube VOD (Público) - BAIXA VÍDEO E GERA ÁUDIO PARA TRANSCRIÇÃO
# ==============================================================================
@app.route("/youtube", methods=["POST"])
def download_and_transcribe():
    data = request.get_json()
    if not data or "url" not in data:
        return jsonify({"error": "URL do YouTube não fornecida."}), 400

    youtube_url = data["url"]
    try:
        result = process_youtube_video(
            youtube_url,
            is_public=True,
            outputs=get_social_output_request(data),
        )
        if "error" in result:
            return jsonify(result), result.get("status_code", 500)
        return send_file(
            result["zip_buffer"],
            mimetype="application/zip",
            as_attachment=True,
            download_name=result["filename"]
        )
    except Exception as e:
        logging.error(f"Erro ao processar o vídeo do YouTube: {str(e)}")
        return jsonify({"error": f"Erro interno ao processar o vídeo: {str(e)}"}), 500

# ==============================================================================
# Endpoint 3: YouTube Short (Público)
# ==============================================================================
@app.route("/youtube_short", methods=["POST"])
def download_and_transcribe_short():
    data = request.get_json()
    if not data or "url" not in data:
        return jsonify({"error": "URL do YouTube Short não fornecida."}), 400

    youtube_url = data["url"]

    try:
        result = process_youtube_video(
            youtube_url,
            is_public=True,
            outputs=get_social_output_request(data),
        )

        # Se houver erro, retorna JSON
        if "error" in result:
            return jsonify(result), result.get("status_code", 500)

        # Caso contrário, envia o ZIP
        return send_file(
            result["zip_buffer"],
            mimetype="application/zip",
            as_attachment=True,
            download_name=result["filename"]
        )

    except Exception as e:
        logging.error(f"[Erro inesperado na rota /youtube_short] {e}", exc_info=True)
        return jsonify({"error": f"Erro interno ao processar o Short: {str(e)}"}), 500
    
    
# Endpoint 4: YouTube VOD (Privado/Membros)
@app.route("/youtube_private", methods=["POST"])
def download_and_transcribe_private():
    data = request.get_json()
    if not data or "url" not in data:
        return jsonify({"error": "URL do YouTube não fornecida."}), 400

    youtube_url = data["url"]
    cookies_path = data.get("cookies")
    
    if not cookies_path or not os.path.exists(cookies_path):
        return jsonify({"error": f"Arquivo de cookies não encontrado ou não fornecido: {cookies_path}"}), 400

    try:
        response_data = process_youtube_video(
            youtube_url,
            cookies_path=cookies_path,
            is_public=False,
            outputs=get_social_output_request(data),
        )
        if "error" in response_data:
            return jsonify(response_data), response_data.get("status_code", 500)
        return send_file(
            response_data["zip_buffer"],
            mimetype="application/zip",
            as_attachment=True,
            download_name=response_data["filename"]
        )
        
    except yt_dlp.utils.DownloadError as de:
        logging.error(f"[yt-dlp] Erro ao baixar o vídeo privado: {de}")
        return jsonify({"error": "Falha ao baixar o vídeo. Verifique a URL, o arquivo de cookies ou se ele expirou."}), 500
    except Exception as e:
        logging.error(f"[Erro inesperado] {e}", exc_info=True)
        return jsonify({"error": f"Erro interno ao processar o vídeo: {str(e)}"}), 500

# ==============================================================================
# Endpoints 11/12: Facebook público e privado
# ==============================================================================
@app.route("/facebook", methods=["POST"])
def download_and_transcribe_facebook():
    data = request.get_json()
    if not data or "url" not in data:
        return jsonify({"error": "URL do Facebook não fornecida."}), 400

    try:
        result = process_social_video(
            data["url"],
            "facebook",
            outputs=get_social_output_request(data),
        )
        if "error" in result:
            return jsonify(result), result.get("status_code", 500)
        return send_file(
            result["zip_buffer"],
            mimetype="application/zip",
            as_attachment=True,
            download_name=result["filename"]
        )
    except Exception as e:
        logging.error(f"[Erro inesperado na rota /facebook] {e}", exc_info=True)
        return jsonify({"error": f"Erro interno ao processar o vídeo do Facebook: {str(e)}"}), 500

@app.route("/facebook_private", methods=["POST"])
def download_and_transcribe_facebook_private():
    data = request.get_json()
    if not data or "url" not in data:
        return jsonify({"error": "URL do Facebook não fornecida."}), 400

    cookies_path = data.get("cookies")
    if not cookies_path or not os.path.exists(cookies_path):
        return jsonify({"error": f"Arquivo de cookies não encontrado ou não fornecido: {cookies_path}"}), 400

    try:
        result = process_social_video(
            data["url"],
            "facebook",
            cookies_path=cookies_path,
            outputs=get_social_output_request(data),
        )
        if "error" in result:
            return jsonify(result), result.get("status_code", 500)
        return send_file(
            result["zip_buffer"],
            mimetype="application/zip",
            as_attachment=True,
            download_name=result["filename"]
        )
    except Exception as e:
        logging.error(f"[Erro inesperado na rota /facebook_private] {e}", exc_info=True)
        return jsonify({"error": f"Erro interno ao processar o vídeo privado do Facebook: {str(e)}"}), 500

# Endpoint 5: YouTube Live Stream
@app.route("/youtube_live", methods=["POST"])
def download_and_transcribe_live():
    data = request.get_json()
    if not data or "url" not in data or "duration_seconds" not in data:
        return jsonify({"error": "URL da Live e/ou duração (duration_seconds) não fornecidas."}), 400

    youtube_url = data["url"]
    # Limita a duração máxima para evitar abuso/tempo de processamento excessivo (Ex: 1 hora = 3600s)
    duration = min(int(data["duration_seconds"]), 3600) 
    cookies_path = data.get("cookies") 

    try:
        response_data = process_youtube_live(youtube_url, duration, cookies_path)
        return jsonify(response_data), 200

    except yt_dlp.utils.DownloadError as de:
        logging.error(f"[yt-dlp] Erro ao baixar a Live: {de}")
        return jsonify({"error": "Falha ao baixar a Live. Verifique a URL e se a transmissão está ativa."}), 500
    except Exception as e:
        logging.error(f"[Erro inesperado] {e}", exc_info=True)
        return jsonify({"error": f"Erro interno ao processar a Live: {str(e)}"}), 500


# ==============================================================================
# ENDPOINTS DE EXTRAÇÃO DE TEXTO (DOCUMENTOS E IMAGENS)
# ==============================================================================

# Endpoint 6: Extração de texto de PDFs
@app.route("/upload_pdf", methods=["POST"])
def upload_pdf():
    """
    Extrai texto de um arquivo PDF enviado pelo usuário (com fallback OCR).
    """
    if "file" not in request.files:
        return jsonify({"error": "Nenhum arquivo enviado."}), 400
    file = request.files["file"]
    if file.filename == "":
        return jsonify({"error": "Nome de arquivo inválido."}), 400

    try:
        # Salva o PDF temporariamente
        pdf_path = os.path.join(app.config["PDFS_FOLDER"], secure_filename(file.filename))
        file.save(pdf_path)
        text = ""

        # --- Tentativa 1: Extrair com pdfplumber ---
        try:
            with pdfplumber.open(pdf_path) as pdf:
                logging.info(f"Número de páginas no PDF: {len(pdf.pages)}")
                for page in pdf.pages:
                    page_text = page.extract_text()
                    if page_text:
                        text += page_text + "\n"
        except Exception as e:
            logging.warning(f"Erro ao ler com pdfplumber: {e}")

        # Normaliza o texto extraído
        adjusted_text = re.sub(r'\s+', ' ', text.strip())

        # --- Fallback: Se pdfplumber falhou ou retornou pouco texto, usa OCR ---
        if not adjusted_text or len(adjusted_text) < 50:  # Ajuste o limite se necessário
            logging.info("Texto muito curto ou vazio. Usando OCR com EasyOCR...")
            try:
                # Converte PDF para imagens (uma imagem por página)
                images = convert_from_path(pdf_path)

                ocr_text = ""
                for i, image in enumerate(images):
                    result = reader.readtext(np.array(image), detail=0, paragraph=True)
                    ocr_text += " ".join(result) + "\n"

                adjusted_text = re.sub(r'\s+', ' ', ocr_text.strip())
            except Exception as e:
                logging.error(f"Erro no OCR com EasyOCR: {str(e)}")
                return jsonify({"error": "Falha ao processar o PDF com OCR."}), 500

        if not adjusted_text:
            return jsonify({"error": "Nenhum texto foi extraído, mesmo com OCR."}), 400

        # --- Salva o texto extraído ---
        text_filename = f"{os.path.splitext(file.filename)[0]}.txt"
        text_path = os.path.join(app.config["OUTPUT_FOLDER"], text_filename)
        with open(text_path, "w", encoding="utf-8") as f:
            f.write(adjusted_text)

        logging.info(f"Texto extraído e salvo em {text_path}")
        return jsonify({"text": adjusted_text}), 200

    except Exception as e:
        logging.error(f"Erro geral ao processar o PDF: {str(e)}")
        return jsonify({"error": "Erro interno ao processar o PDF."}), 500

# Endpoint 7: Extração de texto de documentos DOC/DOCX
@app.route("/upload_doc", methods=["POST"])
def upload_doc():
    if "file" not in request.files: return jsonify({"error": "Nenhum arquivo enviado."}), 400
    file = request.files["file"]
    if file.filename == "": return jsonify({"error": "Nome de arquivo inválido."}), 400
    try:
        doc_filename = secure_filename(file.filename)
        doc_path = os.path.join(app.config["DOCS_FOLDER"], doc_filename)
        file.save(doc_path)
        
        doc = Document(doc_path)
        text = "\n".join([paragraph.text for paragraph in doc.paragraphs])
        adjusted_text = " ".join(text.split())
        text_filename = f"{os.path.splitext(doc_filename)[0]}.txt"
        text_path = os.path.join(OUTPUT_FOLDER, text_filename)
        with open(text_path, "w", encoding="utf-8") as f: f.write(adjusted_text)

        logging.info(f"Texto extraído do documento: {doc_filename}")
        return jsonify({"text": adjusted_text, "filename": text_filename}), 200
    except Exception as e:
        logging.error(f"Erro ao processar o documento: {str(e)}")
        return jsonify({"error": "Erro interno ao processar o documento."}), 500

# Endpoint 8: Extração de texto de imagem (OCR)
@app.route("/upload_image", methods=["POST"])
def upload_image():
    if "file" not in request.files: return jsonify({"error": "Nenhum arquivo enviado."}), 400
    file = request.files["file"]
    if file.filename == "": return jsonify({"error": "Nome de arquivo inválido."}), 400
    
    if not reader: return jsonify({"error": "Erro interno: Leitor OCR não carregado."}), 500
        
    try:
        image_filename = secure_filename(file.filename)
        image_path = os.path.join(IMAGES_FOLDER, image_filename)
        file.save(image_path)
        
        result = reader.readtext(image_path, detail=0) 
        extracted_text = " ".join(result)

        text_filename = f"{os.path.splitext(image_filename)[0]}.txt"
        text_path = os.path.join(OUTPUT_FOLDER, text_filename)
        with open(text_path, "w", encoding="utf-8") as f: f.write(extracted_text)

        logging.info(f"Texto extraído da imagem: {image_filename}")
        return jsonify({"text": extracted_text, "filename": text_filename}), 200
    except Exception as e:
        logging.error(f"Erro ao processar a imagem: {str(e)}")
        return jsonify({"error": "Erro interno ao processar a imagem."}), 500

# ==============================================================================
# ENDPOINTS DE DOWNLOAD
# ==============================================================================

# Endpoint 9: Baixar a transcrição ou texto extraído (TXT)
@app.route("/download/<filename>", methods=["GET"])
def download_transcription(filename):
    try:
        # Nota: O nome do arquivo no disco sempre terá a extensão .txt
        return send_from_directory(
            app.config["OUTPUT_FOLDER"], filename + ".txt", as_attachment=True
        )
    except FileNotFoundError:
        logging.error(f"Arquivo não encontrado: {filename}.txt")
        return jsonify({"error": f"Arquivo '{filename}.txt' não encontrado."}), 404

# Endpoint 10: Baixar o áudio transcrito em MP3
@app.route("/download_audio/<filename>", methods=["GET"])
def download_transcription_audio(filename):
    try:
        wav_path = os.path.join(app.config["AUDIO_FOLDER"], f"{filename}.wav")

        if not os.path.exists(wav_path):
            return jsonify({"error": f"Arquivo '{filename}.wav' não encontrado."}), 404

        mp3_path = os.path.join(app.config["AUDIO_FOLDER"], f"{filename}.mp3")

        # Converte usando FFmpeg se não existir
        if not os.path.exists(mp3_path):
            (
                ffmpeg
                .input(wav_path)
                .output(mp3_path, format="mp3", audio_bitrate="192k")
                .run(overwrite_output=True, capture_stdout=True, capture_stderr=True)
            )
            logging.info(f"Áudio convertido para MP3: {mp3_path}")

        return send_from_directory(
            app.config["AUDIO_FOLDER"], f"{filename}.mp3", as_attachment=True
        )

    except Exception as e:
        logging.error(f"Erro ao processar o áudio: {str(e)}")
        return jsonify({"error": "Erro interno ao processar o áudio para MP3."}), 500
    
# ==============================================================================
# ENDPOINTS DE QRCODE
# ==============================================================================
# === ENDPOINT: QR CODE DE URL COM LOGO ===
@app.route("/qrcode/url", methods=["POST"])
def qrcode_url():
    data = request.form.get('data')
    if 'data' not in request.form:
        return jsonify({"error": "Campo 'data' é obrigatório."}), 400

    url = data.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    logo_file = request.files.get('logo')
    logo_to_use = "assets/logo_qr.png"

    if logo_file and logo_file.filename != '':
        logo_to_use = logo_file.stream

    try:
        buffer = gerar_qr_buffer(url, logo_input=logo_to_use)
        return send_file(buffer, mimetype="image/png", as_attachment=False, download_name="qrcode_url.png")
    except Exception as e:
        logging.error(f"Erro ao gerar QR Code (URL): {e}")
        return jsonify({"error": "Falha ao gerar QR Code."}), 500

# === ENDPOINT: QR CODE PIX POR EMAIL COM LOGO ===
@app.route("/qrcode/email", methods=["POST"])
def qrcode_pix_email():
    data = request.form.get('data')
    if 'data' not in request.form:
        return jsonify({"error": "Campo 'data' é obrigatório."}), 400

    email = data.strip()
    if not validar_email(email):
        return jsonify({"error": "E-mail inválido como chave Pix."}), 400

    nome = request.form.get('nome', '').strip() or "Ricardo Coimbra"
    cidade = request.form.get('cidade', '').strip() or "Sao Paulo"

    logo_file = request.files.get('logo')
    logo_to_use = "assets/logo_qr.png"
    if logo_file and logo_file.filename != '':
        logo_to_use = logo_file.stream

    try:
        payload = gerar_payload_pix(chave_pix=email, nome_recebedor=nome, cidade_recebedor=cidade)
        buffer = gerar_qr_buffer(payload, logo_input=logo_to_use)
        return send_file(buffer, mimetype="image/png", as_attachment=False, download_name=f"pix_email_{email}.png")
    except Exception as e:
        logging.error(f"Erro ao gerar QR Code Pix (email): {e}")
        return jsonify({"error": "Falha ao gerar QR Code Pix."}), 500

# === ENDPOINT: QR CODE PIX POR DOCUMENTO (CPF/CNPJ) COM LOGO ===
@app.route("/qrcode/documento", methods=["POST"])
def qrcode_pix_documento():
    data = request.form.get('data')
    if 'data' not in request.form:
        return jsonify({"error": "Campo 'data' é obrigatório."}), 400

    doc = re.sub(r"\D", "", data.strip())
    if len(doc) == 11:
        chave = doc
    elif len(doc) == 14:
        chave = doc
    else:
        return jsonify({"error": "Documento deve ter 11 (CPF) ou 14 (CNPJ) dígitos."}), 400

    nome = request.form.get('nome', '').strip() or "Ricardo Coimbra"
    cidade = request.form.get('cidade', '').strip() or "Sao Paulo"

    logo_file = request.files.get('logo')
    logo_to_use = "assets/logo_qr.png"
    if logo_file and logo_file.filename != '':
        logo_to_use = logo_file.stream

    try:
        payload = gerar_payload_pix(chave_pix=chave, nome_recebedor=nome, cidade_recebedor=cidade)
        buffer = gerar_qr_buffer(payload, logo_input=logo_to_use)
        filename = f"pix_cpf_cnpj_{doc}.png"
        return send_file(buffer, mimetype="image/png", as_attachment=False, download_name=filename)
    except Exception as e:
        logging.error(f"Erro ao gerar QR Code Pix (documento): {e}")
        return jsonify({"error": "Falha ao gerar QR Code Pix."}), 500

# === ENDPOINT: QR CODE PIX POR TELEFONE COM LOGO ===
@app.route("/qrcode/telefone", methods=["POST"])
def qrcode_pix_telefone():
    data = request.form.get('data')
    if 'data' not in request.form:
        return jsonify({"error": "Campo 'data' é obrigatório."}), 400

    tel = re.sub(r"\D", "", data.strip())
    if not (10 <= len(tel) <= 11):
        return jsonify({"error": "Telefone inválido. Deve ter 10 (fixo) ou 11 (móvel) dígitos."}), 400

    nome = request.form.get('nome', '').strip() or "Ricardo Coimbra"
    cidade = request.form.get('cidade', '').strip() or "Sao Paulo"

    logo_file = request.files.get('logo')
    logo_to_use = "assets/logo_qr.png"
    if logo_file and logo_file.filename != '':
        logo_to_use = logo_file.stream

    try:
        payload = gerar_payload_pix(chave_pix=tel, nome_recebedor=nome, cidade_recebedor=cidade)
        buffer = gerar_qr_buffer(payload, logo_input=logo_to_use)
        filename = f"pix_tel_{tel}.png"
        return send_file(buffer, mimetype="image/png", as_attachment=False, download_name=filename)
    except Exception as e:
        logging.error(f"Erro ao gerar QR Code Pix (telefone): {e}")
        return jsonify({"error": "Falha ao gerar QR Code Pix."}), 500 
    
@app.route("/convert_to_mp3", methods=["POST"])
def convert_audio_to_mp3():
    if "file" not in request.files:
        return jsonify({"error": "Nenhum arquivo de áudio enviado."}), 400
    file = request.files["file"]
    if file.filename == "":
        return jsonify({"error": "Nome de arquivo inválido."}), 400
    
    # Salva o arquivo temporário
    original_filename = secure_filename(file.filename)
    input_path = os.path.join(app.config["AUDIO_FOLDER"], original_filename)
    file.save(input_path)

    # Define caminho de saída .mp3
    base_name = os.path.splitext(original_filename)[0]
    output_filename = f"{base_name}.mp3"
    output_path = os.path.join(app.config["AUDIO_FOLDER"], output_filename)

    try:
        convert_to_mp3(input_path, output_path)
        # Opcional: deletar o arquivo original
        os.remove(input_path)
        return send_file(output_path, as_attachment=True, download_name=output_filename)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ==============================================================================
# GERADOR DE CNPJ ALPHANUMERICO  E VICE VERSA
# ==============================================================================
@app.route('/cnpj/gerar', methods=['GET'])
def gerar_cnpj():
    formatado = request.args.get('formatado', 'false').lower() == 'true'
    cnpj = gerar_cnpj_alfanumerico(formatado=formatado)
    return jsonify({"cnpj": cnpj})

# --- NOVO ENDPOINT EM LOTE ---
@app.route('/cnpj/gerar-lote', methods=['GET'])
def gerar_cnpj_lote():
    # Pega a quantidade da URL, ex: /cnpj/gerar-lote?quantidade=10
    # Se não enviar nada, o padrão é 10
    try:
        quantidade = int(request.args.get('quantidade', 10))
    except ValueError:
        return jsonify({"error": "Quantidade deve ser um número inteiro"}), 400

    formatado = request.args.get('formatado', 'false').lower() == 'true'
    
    # Gera a lista de CNPJs
    lista_cnpjs = [gerar_cnpj_alfanumerico(formatado=formatado) for _ in range(quantidade)]
    
    return jsonify({
        "quantidade": len(lista_cnpjs),
        "cnpjs": lista_cnpjs
    })

@app.route('/cnpj/validar', methods=['POST'])
def validar_cnpj_endpoint():
    data = request.get_json() or {}
    cnpj = data.get('cnpj', '')
    valido = validar_cnpj(cnpj)
    return jsonify({"valido": valido, "cnpj": cnpj})

@app.route('/cnpj/calcular-dv', methods=['POST'])
def calcular_dv_endpoint():
    data = request.get_json() or {}
    base = data.get('base', '')
    try:
        dv = calcular_dv(base)
        return jsonify({"base": base, "dv": dv})
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    
@app.route('/cnpj/alpha-to-numeric', methods=['POST'])
def alpha_to_numeric_endpoint():
    data = request.get_json() or {}
    cnpj = data.get('cnpj', '')
    try:
        numerico = alphanum_to_numeric_expanded(cnpj)
        return jsonify({
            "alfanumerico": cnpj,
            "numerico_expandido": numerico
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route('/cnpj/numeric-to-alpha', methods=['POST'])
def numeric_to_alpha_endpoint():
    data = request.get_json() or {}
    numeric_cnpj = data.get('numeric_cnpj', '')
    strict = data.get('strict', False)
    try:
        alfanumerico = numeric_to_alphanum(numeric_cnpj, strict=strict)
        return jsonify({
            "numerico_origem": numeric_cnpj,
            "alfanumerico_gerado": alfanumerico
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route('/static/swagger.json')
def serve_swagger():
    return send_from_directory('static', 'swagger.json')




# ==============================================================================
# LIMPEZA DE ARQUIVOS EM SEGUNDO PLANO
# ==============================================================================

def cleanup_old_files():
    """Limpa arquivos antigos das pastas com base no intervalo configurado."""
    while True:
        try:
            folders_to_cleanup = [UPLOAD_FOLDER, AUDIO_FOLDER, OUTPUT_FOLDER, IMAGES_FOLDER, PDFS_FOLDER, DOCS_FOLDER]

            if CLEANUP_INTERVAL_DAYS == 0:
                # Limpa arquivos mais velhos que 5 minutos (limpeza "imediata")
                cutoff_time = datetime.now() - timedelta(minutes=5) 
            else:
                # Limpa arquivos mais velhos que CLEANUP_INTERVAL_DAYS
                cutoff_time = datetime.now() - timedelta(days=CLEANUP_INTERVAL_DAYS)

            for folder in folders_to_cleanup:
                if os.path.exists(folder):
                    for filename in os.listdir(folder):
                        file_path = os.path.join(folder, filename)
                        
                        if os.path.isfile(file_path):
                            file_mod_time = datetime.fromtimestamp(os.path.getmtime(file_path))
                            if file_mod_time < cutoff_time:
                                os.remove(file_path)
                                logging.info(f"Arquivo removido: {file_path} (Antigo: {file_mod_time.strftime('%Y-%m-%d %H:%M:%S')})")

        except Exception as e:
            logging.error(f"Erro durante a limpeza de arquivos: {str(e)}")

        # Intervalo de espera para a próxima execução da limpeza
        if CLEANUP_INTERVAL_DAYS > 0:
            time.sleep(24 * 60 * 60) # Espera 24 horas
        else:
            time.sleep(60 * 60) # Espera 1 hora se a limpeza for imediata

# Inicia o processo de limpeza em segundo plano
if CLEANUP_INTERVAL_DAYS >= 0:
    cleanup_thread = threading.Thread(target=cleanup_old_files, daemon=True)
    cleanup_thread.start()
    logging.info(f"Thread de limpeza de arquivos iniciada. Intervalo: {CLEANUP_INTERVAL_DAYS} dias.")

# ==============================================================================
# SWAGGER UI (Documentação da API)
# ==============================================================================

# Configuração do Swagger UI
SWAGGER_URL = "/swagger"
# Nota: Você deve ter o arquivo swagger.json no diretório static/
API_URL = "/static/swagger.json" 
swaggerui_blueprint = get_swaggerui_blueprint(
    SWAGGER_URL,
    API_URL,
    config={
        "app_name": "Transcrição e Extração de Mídia API",
        "operationsSorter": "alpha",
        "tagsSorter": "alpha",
    },
)
app.register_blueprint(swaggerui_blueprint, url_prefix=SWAGGER_URL)

# ==============================================================================
# EXECUÇÃO DA API
# ==============================================================================

if __name__ == "__main__":
    # Use host='0.0.0.0' para acessar de outras máquinas na rede local
    logging.info("Iniciando a API Flask...")
    app.run(host='0.0.0.0', debug=False)