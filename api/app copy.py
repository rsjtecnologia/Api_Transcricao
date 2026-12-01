# --- IMPORTS EXISTENTES ---
from flask import Flask, request, jsonify, send_from_directory, send_file
from werkzeug.utils import secure_filename
import os
import time
import ffmpeg
import logging
from whisper import load_model
from flask_cors import CORS 
from flask_swagger_ui import get_swaggerui_blueprint
import yt_dlp
import warnings 
import re 
from pydub import AudioSegment
from PIL import Image  # <-- Já está aqui! (não precisa duplicar)
import pdfplumber
from pdf2image import convert_from_path
import easyocr
from docx import Document
import threading
from datetime import datetime, timedelta
import numpy as np  # Adicione este! Necessário para o EasyOCR

# --- NOVOS IMPORTS PARA QR CODE (adicione aqui) ---
from io import BytesIO
import qrcode
import zipfile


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

app = Flask(__name__)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["AUDIO_FOLDER"] = AUDIO_FOLDER
app.config["OUTPUT_FOLDER"] = OUTPUT_FOLDER
app.config["IMAGES_FOLDER"] = IMAGES_FOLDER
app.config["PDFS_FOLDER"] = PDFS_FOLDER
app.config["DOCS_FOLDER"] = DOCS_FOLDER
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_SIZE 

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

    logging.info(f"Iniciando conversão de {input_path} para {output_path}")
    try:
        (
            ffmpeg.input(input_path)
            .output(output_path, format="mp3", audio_bitrate="192k")
            .run(overwrite_output=True, capture_stdout=True, capture_stderr=True)
        )
        logging.info(f"Áudio convertido para MP3: {output_path}")
    except ffmpeg.Error as e:
        error_details = e.stderr.decode() if e.stderr else "Detalhes não disponíveis."
        logging.error(f"Erro ao converter áudio para MP3 com FFmpeg: {error_details}")
        raise ValueError(f"Falha na conversão para MP3: {error_details}")
def convert_to_mp3(input_path: str, output_path: str):
    """Converte qualquer formato de áudio suportado pelo FFmpeg para MP3."""
    try:
        audio = AudioSegment.from_file(input_path)
        audio.export(output_path, format="mp3", bitrate="192k")
        logging.info(f"Áudio convertido para MP3: {output_path}")
    except Exception as e:
        logging.error(f"Erro ao converter áudio para MP3: {e}")
        raise ValueError(f"Falha na conversão para MP3: {str(e)}")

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

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

def extract_audio(input_path, audio_path):
    """Converte qualquer arquivo de mídia (vídeo ou áudio) para o formato WAV otimizado para Whisper."""
    try:
        (
            ffmpeg.input(input_path)
            .filter("afftdn", nr=12) # Reduz ruído de fundo
            .filter("loudnorm") # Normaliza o volume do áudio
            .output(audio_path, format="wav", acodec="pcm_s16le", ac=1, ar="16k") 
            .run(overwrite_output=True, capture_stdout=True, capture_stderr=True)
        )
        logging.info(f"Áudio extraído/convertido com sucesso: {audio_path}")
    except ffmpeg.Error as e:
        error_details = e.stderr.decode() if e.stderr else "Detalhes não disponíveis."
        logging.error(f"Erro ao extrair áudio: {error_details}")
        raise ValueError(f"Erro ao processar o áudio com FFmpeg. Detalhes: {error_details}")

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

def process_youtube_video(youtube_url, cookies_path=None, is_public=True):
    # As funções 'sanitize_filename', 'app', 'model' e 'extract_audio'
    # devem ser definidas e acessíveis no escopo deste código.
    
    if not model:
        raise Exception("Modelo Whisper não carregado. Verifique os logs de inicialização.")
    
    # === 1. Extrair título do vídeo (Manter o tratamento genérico aqui está ok) ===
    try:
        ydl_info_opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": False,
        }
        if cookies_path:
            ydl_info_opts["cookiefile"] = cookies_path

        with yt_dlp.YoutubeDL(ydl_info_opts) as ydl:
            info = ydl.extract_info(youtube_url, download=False)
            title = info.get("title", "youtube_video")
    except Exception as e:
        logging.error(f"Erro ao extrair informações do vídeo: {e}")
        return {"error": "Não foi possível obter informações do vídeo. Verifique a URL ou se há restrições de acesso."}

    # === 2. Sanitizar nome e definir caminhos ===
    sanitized_title = sanitize_filename(title)
    # ATENÇÃO: Corrigi a template de caminho. Não use a extensão no template se for mp4 no final.
    video_path_template = os.path.join(app.config["UPLOAD_FOLDER"], sanitized_title)
    audio_path = os.path.join(app.config["AUDIO_FOLDER"], f"{sanitized_title}.wav")
    output_text_path = os.path.join(app.config["OUTPUT_FOLDER"], f"{sanitized_title}.txt")
    downloaded_file = None # Inicializa para o bloco de erro

    # === 3. Opções do yt-dlp ===
    ydl_opts = {
        # Para shorts e vídeos, esta é uma boa opção. Requer FFmpeg.
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]",
        # Usamos o caminho sem a extensão, o yt-dlp e o merge_output_format cuidam disso.
        "outtmpl": video_path_template, 
        "quiet": True,
        "no_warnings": True,
        "merge_output_format": "mp4", # Garante que o arquivo final seja MP4
        # Não precisa do FFmpegVideoConvertor se já definimos o merge_output_format
        # "postprocessors": [{"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}],
        "noplaylist": True,
        "retries": 5,
        "fragment_retries": 10,
        "socket_timeout": 60,
        "http_headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        },
    }

    if cookies_path:
        ydl_opts["cookiefile"] = cookies_path

    # === 4. Baixar o vídeo/áudio (Ajuste de Tratamento de Erro Aqui) ===
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(youtube_url, download=True)
            # O caminho real do arquivo baixado (com a extensão .mp4)
            downloaded_file = ydl.prepare_filename(info)
            filename_with_ext = os.path.basename(downloaded_file)
            logging.info(f"Vídeo baixado com sucesso: {filename_with_ext}")
            
    # === ESTE É O AJUSTE CHAVE! Trata o erro específico do yt-dlp ===
    except yt_dlp.utils.DownloadError as de:
        error_message = f"Falha ao baixar o vídeo. Erro detalhado: {str(de)}"
        logging.error(f"[yt-dlp] {error_message}")
        return {"error": error_message}
        
    # Mantém o catch de exceções inesperadas durante o download
    except Exception as e:
        error_message = f"Erro inesperado durante o download: {str(e)}"
        logging.error(error_message, exc_info=True)
        return {"error": error_message}
    # =================================================================

    # === 5. Detectar arquivo baixado (Este bloco se torna menos necessário com o ajuste acima, mas mantive para segurança) ===
    # A variável 'downloaded_file' deve conter o caminho correto após o bloco 'try' acima.
    if not downloaded_file or not os.path.exists(downloaded_file):
        # Tenta a busca manual se 'downloaded_file' falhar (caso de falha de 'prepare_filename')
        for file in os.listdir(app.config["UPLOAD_FOLDER"]):
            if file.startswith(sanitized_title):
                downloaded_file = os.path.join(app.config["UPLOAD_FOLDER"], file)
                break
                
        if not downloaded_file or not os.path.exists(downloaded_file):
            logging.error(f"Nenhum arquivo encontrado após download: {sanitized_title}")
            return {"error": "Download concluído, mas o arquivo final não foi localizado. Verifique permissões."}
    
    filename_with_ext = os.path.basename(downloaded_file)


    # === 6. Extrair áudio ===
    try:
        extract_audio(downloaded_file, audio_path)
    except Exception as e:
        # Se o download deu certo, mas a extração do áudio falha, é um erro de FFmpeg/codec
        logging.error(f"Erro ao extrair áudio: {e}")
        return {"error": f"Falha ao extrair o áudio do vídeo. Verifique se o FFmpeg está instalado. Erro: {str(e)}"}

    # === 7. Transcrever com Whisper ===
    try:
        start_time = time.time()
        result = model.transcribe(audio_path, language="pt")
        processing_time = round(time.time() - start_time, 2)
    except Exception as e:
        logging.error(f"Erro na transcrição: {e}")
        return {"error": "Erro ao transcrever o áudio. Verifique se o modelo Whisper está funcional."}

    # === 8. Salvar transcrição e Limpeza ===
    try:
        with open(output_text_path, "w", encoding="utf-8") as f:
            f.write(result["text"])
            
        # Limpeza do arquivo de áudio
        if os.path.exists(audio_path):
             os.remove(audio_path)
             
        logging.info(f"Transcrição concluída para {filename_with_ext} em {processing_time} segundos.")
    except Exception as e:
        logging.error(f"Erro ao salvar transcrição: {e}")
        return {"error": "Falha ao salvar a transcrição. Verifique permissões de escrita."}

    return {
        "filename": filename_with_ext,
        "transcription": result["text"],
        "processing_time_seconds": processing_time,
    }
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
    if not model:
        return jsonify({"error": "Erro interno: Modelo de transcrição não carregado."}), 500

    filename = secure_filename(file.filename)
    video_path = os.path.join(app.config["UPLOAD_FOLDER"], filename)
    file.save(video_path)
    logging.info(f"Arquivo recebido: {filename}")

    try:
        base_name = os.path.splitext(filename)[0]
        wav_path = os.path.join(app.config["AUDIO_FOLDER"], f"{base_name}.wav")
        mp3_path = os.path.join(app.config["AUDIO_FOLDER"], f"{base_name}.mp3") # Caminho do MP3
        text_path = os.path.join(app.config["OUTPUT_FOLDER"], f"{base_name}.txt")

        # 1. Extrai o áudio para WAV
        extract_audio(video_path, wav_path)

        # 2. Converte o WAV para MP3
        convert_to_mp3_tovideo(wav_path, mp3_path)  # Usa sua função existente

        # 3. Transcreve o áudio (pode usar o WAV ou MP3, mas o WAV é mais preciso para Whisper)
        transcription, processing_time = _save_and_transcribe(wav_path, text_path)

        # 4. Cria ZIP na memória com: vídeo original, áudio MP3, texto TXT
        zip_buffer = BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(video_path, arcname=filename)           # Vídeo original
            zf.write(mp3_path, arcname=f"{base_name}.mp3")   # Áudio em MP3
            zf.write(text_path, arcname=f"{base_name}.txt")  # Texto transcrito
        zip_buffer.seek(0)

        # 5. Limpa todos os arquivos temporários (vídeo, WAV, MP3, TXT)
        for p in [video_path, wav_path, mp3_path, text_path]:
            if os.path.exists(p):
                os.remove(p)

        logging.info(f"Pacote ZIP pronto para {filename}. Arquivos temporários removidos.")
        return send_file(
            zip_buffer,
            mimetype="application/zip",
            as_attachment=True,
            download_name=f"{base_name}_pacote.zip"
        )

    except Exception as e:
        logging.error(f"Erro ao processar o vídeo: {str(e)}")
        # Tenta limpar em caso de erro
        for p in [
            video_path,
            os.path.join(app.config["AUDIO_FOLDER"], f"{os.path.splitext(filename)[0]}.wav"),
            os.path.join(app.config["AUDIO_FOLDER"], f"{os.path.splitext(filename)[0]}.mp3"),
            os.path.join(app.config["OUTPUT_FOLDER"], f"{os.path.splitext(filename)[0]}.txt")
        ]:
            if os.path.exists(p):
                os.remove(p)
        return jsonify({"error": f"Erro interno ao processar o vídeo: {str(e)}"}), 500
    
# ==============================================================================
# Endpoint 2: YouTube VOD (Público) - BAIXA VÍDEO E GERA ÁUDIO PARA TRANSCRIÇÃO
# ==============================================================================
# @app.route("/youtube", methods=["POST"])
# def download_and_transcribe():
#     data = request.get_json()
#     if not data or "url" not in data:
#         return jsonify({"error": "URL do YouTube não fornecida."}), 400

#     youtube_url = data["url"]
    
#     # Define o caminho de saída para o VÍDEO COMPLETO
#     video_output_template = os.path.join(app.config["UPLOAD_FOLDER"], "%(title)s.%(ext)s")
#     video_path = None # Variável para armazenar o caminho final do vídeo
    
#     try:
#         # 1. OPÇÕES PARA BAIXAR O VÍDEO COMPLETO
#         ydl_opts = {
#             # Tenta pegar o melhor formato que junte vídeo e áudio, senão mescla.
#             # Requer FFmpeg para mesclar formatos separados (o mais comum para vídeos HD).
#             "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]", 
#             "outtmpl": video_output_template,
#             "quiet": True,
#             "no_warnings": True,
            
#             # Adicionando o downloader externo para robustez (aria2c deve estar instalado)
#             "external_downloader": "aria2c", 
#             "external_downloader_args": ["-x16", "-k1M"],
#         }
        
#         with yt_dlp.YoutubeDL(ydl_opts) as ydl:
#             # Extrai info e força o download
#             info = ydl.extract_info(youtube_url, download=True)
            
#             # Obtém o caminho final do arquivo de VÍDEO baixado
#             video_path = ydl.prepare_filename(info)
#             filename = os.path.basename(video_path)
#             logging.info(f"Vídeo baixado com sucesso: {filename}")

#         # 2. EXTRAÇÃO DE ÁUDIO PARA TRANSCRIÇÃO
#         # Define o nome do arquivo de áudio
#         audio_filename = f"{os.path.splitext(filename)[0]}.wav"
#         audio_path = os.path.join(app.config["AUDIO_FOLDER"], audio_filename)
        
#         # Chama sua função para extrair o áudio do VÍDEO baixado
#         # ATENÇÃO: Sua função 'extract_audio(video_path, audio_path)' deve funcionar
#         # (Provavelmente usando o FFmpeg).
#         extract_audio(video_path, audio_path)
#         logging.info(f"Áudio extraído com sucesso: {audio_filename}")

#         # 3. TRANSCRIÇÃO (Mesma lógica anterior)
#         start_time = time.time()
#         result = model.transcribe(audio_path, language="pt") 
#         end_time = time.time()
#         processing_time = round(end_time - start_time, 2)

#         # 4. SALVAMENTO DO TRANSCRIPT E LIMPEZA
#         output_path = os.path.join(
#             app.config["OUTPUT_FOLDER"], f"{os.path.splitext(filename)[0]}.txt"
#         )
#         with open(output_path, "w", encoding="utf-8") as f:
#             f.write(result["text"])

#         # Limpeza: Você decide se o vídeo e o áudio devem ser mantidos ou excluídos
#         # Se você quer manter o vídeo, NÃO remova 'video_path'
#         # É recomendado remover o áudio temporário usado para transcrição
#         os.remove(audio_path)
#         logging.info(f"Arquivo de áudio temporário {audio_path} removido.")

#         logging.info(
#             f"Transcrição concluída para {filename} em {processing_time} segundos."
#         )
        
#         return (
#             jsonify(
#                 {
#                     "filename_video": filename,
#                     "transcription": result["text"],
#                     "processing_time_seconds": processing_time,
#                     # O vídeo final está em 'app.config["UPLOAD_FOLDER"] / filename'
#                 }
#             ),
#             200,
#         )
            
#     # === TRATAMENTO DE ERROS DETALHADO ===
#     except yt_dlp.utils.DownloadError as de:
#         # Se falhar, tenta limpar o que sobrou (arquivos parciais)
#         if video_path and os.path.exists(video_path):
#              os.remove(video_path)
        
#         error_message = f"Falha ao baixar o vídeo (yt-dlp). Verifique a URL ou o FFmpeg. Erro: {str(de)}"
#         logging.error(f"[yt-dlp] {error_message}")
#         return jsonify({"error": error_message}), 500
        
#     except Exception as e:
#         # Trata erros gerais, incluindo problemas na extração de áudio
#         error_message = f"Erro interno ao processar o vídeo: {str(e)}"
#         logging.error(f"[Erro inesperado] {e}", exc_info=True)
#         return jsonify({"error": error_message}), 500
@app.route("/youtube", methods=["POST"])
def download_and_transcribe():
    data = request.get_json()
    if not data or "url" not in data:
        return jsonify({"error": "URL do YouTube não fornecida."}), 400

    youtube_url = data["url"]
    video_output_template = os.path.join(app.config["UPLOAD_FOLDER"], "%(title)s.%(ext)s")

    try:
        # Baixa o vídeo
        ydl_opts = {
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]",
            "outtmpl": video_output_template,
            "quiet": True,
            "no_warnings": True,
            "merge_output_format": "mp4",
            "external_downloader": "aria2c",
            "external_downloader_args": ["-x16", "-k1M"],
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(youtube_url, download=True)
            video_path = ydl.prepare_filename(info)
            filename = os.path.basename(video_path)
            logging.info(f"Vídeo baixado: {filename}")

        base_name = os.path.splitext(filename)[0]
        wav_path = os.path.join(app.config["AUDIO_FOLDER"], f"{base_name}.wav")
        mp3_path = os.path.join(app.config["AUDIO_FOLDER"], f"{base_name}.mp3")
        text_path = os.path.join(app.config["OUTPUT_FOLDER"], f"{base_name}.txt")

        # Extrai áudio WAV
        extract_audio(video_path, wav_path)

        # Converte para MP3
        convert_to_mp3(wav_path, mp3_path)

        # Transcreve
        transcription, processing_time = _save_and_transcribe(wav_path, text_path)

        # Cria ZIP com vídeo, MP3 e TXT
        zip_buffer = BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(video_path, arcname=filename)
            zf.write(mp3_path, arcname=f"{base_name}.mp3")
            zf.write(text_path, arcname=f"{base_name}.txt")
        zip_buffer.seek(0)

        # Limpa tudo
        for p in [video_path, wav_path, mp3_path, text_path]:
            if os.path.exists(p):
                os.remove(p)

        logging.info(f"Pacote ZIP gerado para {filename}. Arquivos temporários removidos.")
        return send_file(
            zip_buffer,
            mimetype="application/zip",
            as_attachment=True,
            download_name=f"{base_name}_pacote.zip"
        )

    except Exception as e:
        logging.error(f"Erro ao processar o vídeo do YouTube: {str(e)}")
        # Tenta limpar em caso de erro
        for p in [
            video_path if 'video_path' in locals() else None,
            os.path.join(app.config["AUDIO_FOLDER"], f"{os.path.splitext(filename)[0]}.wav") if 'filename' in locals() else None,
            os.path.join(app.config["AUDIO_FOLDER"], f"{os.path.splitext(filename)[0]}.mp3") if 'filename' in locals() else None,
            os.path.join(app.config["OUTPUT_FOLDER"], f"{os.path.splitext(filename)[0]}.txt") if 'filename' in locals() else None
        ]:
            if p and os.path.exists(p):
                os.remove(p)
        return jsonify({"error": f"Erro interno ao processar o vídeo: {str(e)}"}), 500
# Endpoint 3: YouTube Short (Público)
@app.route("/youtube_short", methods=["POST"])
def download_and_transcribe_short():
    data = request.get_json()
    if not data or "url" not in data:
        return jsonify({"error": "URL do YouTube Short não fornecida."}), 400

    youtube_url = data["url"]
    
    try:
        response_data = process_youtube_video(youtube_url, is_public=True) 
        return jsonify(response_data), 200

    except yt_dlp.utils.DownloadError as de:
        logging.error(f"[yt-dlp] Erro ao baixar o Short: {de}")
        return jsonify({"error": "Falha ao baixar o Short. Verifique a URL ou se há restrição de IP/formato."}), 500
    except Exception as e:
        logging.error(f"[Erro inesperado] {e}", exc_info=True)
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
        response_data = process_youtube_video(youtube_url, cookies_path=cookies_path, is_public=False)
        return jsonify(response_data), 200
        
    except yt_dlp.utils.DownloadError as de:
        logging.error(f"[yt-dlp] Erro ao baixar o vídeo privado: {de}")
        return jsonify({"error": "Falha ao baixar o vídeo. Verifique a URL, o arquivo de cookies ou se ele expirou."}), 500
    except Exception as e:
        logging.error(f"[Erro inesperado] {e}", exc_info=True)
        return jsonify({"error": f"Erro interno ao processar o vídeo: {str(e)}"}), 500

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
        # Assume que o áudio original do Whisper está em WAV
        wav_path = os.path.join(app.config["AUDIO_FOLDER"], f"{filename}.wav")
        if not os.path.exists(wav_path):
            return jsonify({"error": f"Arquivo '{filename}.wav' não encontrado. Primeiro transcreva o áudio."}), 404

        mp3_path = os.path.join(app.config["AUDIO_FOLDER"], f"{filename}.mp3")
        
        # Converte para MP3 apenas se o arquivo MP3 não existir
        if not os.path.exists(mp3_path):
            audio = AudioSegment.from_wav(wav_path)
            audio.export(mp3_path, format="mp3")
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
    SWAGGER_URL, API_URL, config={"app_name": "Transcrição e Extração de Mídia API"}
)
app.register_blueprint(swaggerui_blueprint, url_prefix=SWAGGER_URL)

# ==============================================================================
# EXECUÇÃO DA API
# ==============================================================================

if __name__ == "__main__":
    # Use host='0.0.0.0' para acessar de outras máquinas na rede local
    logging.info("Iniciando a API Flask...")
    app.run(host='0.0.0.0', debug=False)