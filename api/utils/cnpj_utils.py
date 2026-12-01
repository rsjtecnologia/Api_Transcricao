import re
import random
import string

# -------------------------
# Constantes
# -------------------------
ALLOWED_CHARS = string.ascii_uppercase + string.digits
CHAR_TO_VALUE = {ch: (ord(ch) - 48) for ch in ALLOWED_CHARS}  # ASCII - 48
PESOS_BASE = list(range(2, 10))  # [2,3,4,5,6,7,8,9]
FMT_REGEX = r'(^([A-Z]|\d){2}\.([A-Z]|\d){3}\.([A-Z]|\d){3}\/([A-Z]|\d){4}(\-\d{2})?$)'


# -------------------------
# Utilidades de formatação
# -------------------------
def remover_pontuacao(s: str) -> str:
    return ''.join(ch for ch in s if ch not in './-')


def formatar(base12: str, dv: str | None = None) -> str:
    """Formata como aa.aaa.aaa/aaaa-dd (com DV) ou aa.aaa.aaa/aaaa (sem DV)."""
    b = remover_pontuacao(base12).upper()
    if len(b) != 12:
        raise ValueError('Base deve ter 12 caracteres para formatação.')
    f = f"{b[0:2]}.{b[2:5]}.{b[5:8]}/{b[8:12]}"
    return f if dv is None else f"{f}-{dv}"


# -------------------------
# Conversão de caracteres
# -------------------------
def converter_para_valores(cnpj: str):
    """Converte caracteres (0-9, A-Z) para valores numéricos usando ASCII-48."""
    cnpj = cnpj.upper()
    if not all(ch in ALLOWED_CHARS for ch in cnpj):
        raise ValueError('CNPJ contém caracteres inválidos. Use apenas A-Z e 0-9.')
    return [CHAR_TO_VALUE[ch] for ch in cnpj]


# -------------------------
# Cálculo de DV (módulo 11)
# -------------------------
def _soma_ponderada(valores):
    """Repete pesos 2..9 até o tamanho, aplica da direita para a esquerda."""
    tam = len(valores)
    pesos = (PESOS_BASE * ((tam + 7) // 8))[:tam]
    pesos.reverse()  # direita -> esquerda
    return sum(v * p for v, p in zip(valores, pesos))


def _dv_de_soma(soma: int) -> int:
    resto = soma % 11
    return 0 if resto < 2 else 11 - resto


def calcular_dv(base12: str) -> str:
    base12 = remover_pontuacao(base12).upper()
    if len(base12) != 12:
        raise ValueError('Base do CNPJ deve ter exatamente 12 caracteres.')
    valores = converter_para_valores(base12)
    dv1 = _dv_de_soma(_soma_ponderada(valores))
    dv2 = _dv_de_soma(_soma_ponderada(valores + [dv1]))
    return f"{dv1}{dv2}"


# -------------------------
# Geração e validação
# -------------------------
def gerar_cnpj_alfanumerico(formatado: bool = False) -> str:
    base = ''.join(random.choices(ALLOWED_CHARS, k=12))
    dv = calcular_dv(base)
    return formatar(base, dv) if formatado else base + dv


def validar_cnpj(cnpj: str) -> bool:
    cnpj_limp = remover_pontuacao(cnpj).upper()
    if len(cnpj_limp) not in (12, 14):
        return False
    if len(cnpj_limp) == 12:
        try:
            _ = calcular_dv(cnpj_limp)
            return True
        except Exception:
            return False
    base = cnpj_limp[:12]
    dv = cnpj_limp[12:]
    if not dv.isdigit() or len(dv) != 2:
        return False
    try:
        return calcular_dv(base) == dv
    except Exception:
        return False


def valida_formato(cnpj: str) -> bool:
    return re.match(FMT_REGEX, cnpj.upper()) is not None


# -------------------------
# Conversões adicionais
# -------------------------
def char_to_value(ch: str) -> int:
    ch = ch.upper()
    if ch not in CHAR_TO_VALUE:
        raise ValueError(f'Caractere inválido: {ch}')
    return CHAR_TO_VALUE[ch]


def numeric_to_alphanum(cnpj_numeric: str, strict: bool = False) -> str:
    """
    Converte CNPJ numérico (14 dígitos) para formato alfanumérico (12 caracteres + DV).
    Estratégia:
    - Lê os 12 primeiros dígitos e tenta agrupar pares para mapear letras (A-Z = 17..42).
    - Caso não forme letra, mantém dígito original.
    - Preenche até 12 caracteres.
    - Calcula DV alfanumérico e compara com DV numérico se strict=True.
    Retorna formatado: aa.aaa.aaa/aaaa-dd
    """
    cnpj_numeric = re.sub(r'\D', '', cnpj_numeric)
    if len(cnpj_numeric) != 14:
        raise ValueError('CNPJ deve ter 14 dígitos.')
    
    # Extrai base numérica (12 dígitos) e DV numérico
    digits = [int(d) for d in cnpj_numeric[:12]]
    dv_numeric = cnpj_numeric[12:]
    
    result = []
    i = 0
    while i < len(digits):
        if i < len(digits) - 1:
            two = digits[i] * 10 + digits[i + 1]
            if 17 <= two <= 42:  # Mapeia para letra
                result.append(chr(two + 48))  # A=17 → 'A'
                i += 2
                continue
        result.append(str(digits[i]))
        i += 1
    
    # Garante 12 caracteres
    while len(result) < 12:
        result.append('0')
    
    base = ''.join(result[:12])
    dv_calc = calcular_dv(base)
    
    if strict and dv_numeric != dv_calc:
        raise ValueError('DV numérico não corresponde ao DV alfanumérico calculado.')
    
    return formatar(base, dv_calc)
def alphanum_to_numeric_expanded(cnpj_alpha: str) -> str:
    """
    Converte CNPJ alfanumérico (14 chars) para representação numérica expandida.
    Ex.: '12.ABC.345/01DE-35' → '1217181934501202135'
    Valida DV antes de converter.
    """
    clean = re.sub(r'[^0-9A-Z]', '', cnpj_alpha.upper())
    if len(clean) != 14:
        raise ValueError('CNPJ alfanumérico deve ter 14 caracteres.')
    
    base = clean[:12]
    dv_provided = clean[12:]
    dv_expected = calcular_dv(base)
    if dv_provided != dv_expected:
        raise ValueError('DV inválido.')
    
    return ''.join(str(char_to_value(c)) for c in clean)

