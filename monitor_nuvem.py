"""
Monitor de vagas de eletivas - SGA Insper (versao NUVEM / GitHub Actions)
Roda sozinho nos servidores do GitHub. Seus dados ficam nos "Secrets" do repositorio:
  SGA_USUARIO, SGA_SENHA, EMAIL_REMETENTE, EMAIL_SENHA_APP
Para mudar as eletivas, edite a lista DISCIPLINAS abaixo.
"""
import os, re, sys, time, json, random, smtplib
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

# Nomes (ou códigos) das eletivas exatamente como aparecem na tela do SGA.
# Pode ser só um trecho único do nome, ex.: "Machine Learning" ou o código.
DISCIPLINAS = [
    "GESTÃO DE OPERAÇÕES",
    "DECISION MAKING AND NEGOTIATION",
    "LLM: PROMPTS AND APPLICATIONS",
    "NEUROENGENHARIA: DO NEURÔNIO AO SINAL",
    "SUPPLY CHAIN DISCOVER PROGRAM",
]

# Intervalo entre verificações, em segundos (com uma pequena variação aleatória).
# Não coloque muito baixo: 3 a 5 minutos é razoável e não sobrecarrega o sistema.
INTERVALO_SEGUNDOS = 180

# Filtros da tela "Adicionar" (basta um trecho do texto da opcao)
FILTRO_TIPO = "Habilitação"
FILTRO_GRUPO = "GRUPO DE ELETIVAS"

URL_LOGIN = "https://sga.insper.edu.br/AOnline/"
URL_DISCIPLINAS = "https://sga.insper.edu.br/AOnline/#/home/matricula/disciplinas"

# Padrões usados para ler a quantidade de vagas no texto da linha da disciplina.
# Ajuste depois de olhar o arquivo pagina_disciplinas.txt gerado no --debug.
PADROES_VAGAS = [
    r"vagas?\s*(?:dispon[ií]veis|livres|restantes)?\s*[:\-]?\s*(\d+)",
    r"(\d+)\s*vagas?",
]

# Seletores de elementos que costumam representar "uma linha" de disciplina.
SELETORES_LINHA = ["tr", "mat-row", "li", ".card", ".row"]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

SMTP_HOST = "smtp.gmail.com"
SMTP_PORTA = 465

# ========================================================================

SGA_USUARIO = os.environ["SGA_USUARIO"].strip()
SGA_SENHA = os.environ["SGA_SENHA"]
EMAIL_REMETENTE = os.environ["EMAIL_REMETENTE"].strip()
EMAIL_SENHA_APP = os.environ["EMAIL_SENHA_APP"].replace(" ", "")
EMAIL_DESTINO = (os.environ.get("EMAIL_DESTINO") or EMAIL_REMETENTE).strip()

# Quanto tempo cada execucao fica conferindo (o GitHub inicia uma nova a cada 30 min)
DURACAO_MIN = int(os.environ.get("DURACAO_MIN", "28"))
ARQ_ESTADO = "estado.json"
BRT = timezone(timedelta(hours=-3))


def log(msg):
    print(f"[{datetime.now(BRT):%d/%m %H:%M:%S}] {msg}", flush=True)


def enviar_email(assunto, corpo, alerta=True):
    msg = EmailMessage()
    msg["Subject"] = assunto
    msg["From"] = EMAIL_REMETENTE
    msg["To"] = EMAIL_DESTINO
    msg.set_content(corpo)
    erros = []
    try:
        with smtplib.SMTP_SSL(SMTP_HOST, 465, timeout=30) as s:
            s.login(EMAIL_REMETENTE, EMAIL_SENHA_APP)
            s.send_message(msg)
        log(f"E-mail enviado: {assunto}")
        return True
    except Exception as e:
        erros.append(f"porta 465: {e!r}")
    try:
        with smtplib.SMTP(SMTP_HOST, 587, timeout=30) as s:
            s.starttls()
            s.login(EMAIL_REMETENTE, EMAIL_SENHA_APP)
            s.send_message(msg)
        log(f"E-mail enviado: {assunto}")
        return True
    except Exception as e:
        erros.append(f"porta 587: {e!r}")
    log("!!! NAO CONSEGUI MANDAR E-MAIL (" + " | ".join(erros) + "). Aviso so na tela: " + assunto)
    return False


def _na_tela_de_login(page):
    return "#/login" in page.url or page.locator("input[name=password]:visible").count() > 0


def fazer_login(page, permitir_manual=False):
    page.goto(URL_LOGIN, timeout=60000)
    # Espera a tela de login aparecer de verdade (o site demora a montar)
    try:
        page.locator("input[name=password]").wait_for(state="visible", timeout=30000)
    except PWTimeout:
        if "#/login" not in page.url:
            log("Ja estava logada")
            return
        raise RuntimeError("A tela de login do SGA nao carregou")
    usuario = page.locator("input[name=username]")
    senha = page.locator("input[name=password]")
    usuario.wait_for(state="visible", timeout=30000)
    # Digita tecla por tecla para a pagina "perceber" e liberar o botao Login
    usuario.click()
    usuario.fill("")
    usuario.press_sequentially(SGA_USUARIO, delay=60)
    senha.click()
    senha.fill("")
    senha.press_sequentially(SGA_SENHA, delay=60)
    page.wait_for_timeout(800)
    botao = page.locator("button:has-text('Login'), button:has-text('Entrar'), button[type=submit]").first
    try:
        botao.click(timeout=5000)
    except Exception:
        senha.press("Enter")
    # Espera sair da tela de login (ate 40s)
    for _ in range(40):
        page.wait_for_timeout(1000)
        if not _na_tela_de_login(page):
            log("Login OK")
            return
    # Ainda na tela de login: mostra a mensagem que o site exibiu
    try:
        page.screenshot(path="erro_login.png", full_page=True)
    except Exception:
        pass
    msg_site = re.sub(r"\s+", " ", page.inner_text("body"))[:300]
    if permitir_manual:
        log("Nao consegui entrar sozinho. Mensagem na tela: " + msg_site)
        input("\n>>> Faca o login VOCE MESMA no navegador que abriu e depois aperte Enter aqui...")
        if not _na_tela_de_login(page):
            log("Login manual OK")
            return
    raise RuntimeError("Login falhou. Mensagem do site: " + msg_site +
                       " (print salvo em erro_login.png)")


def _escolher_opcao(page, select, trecho):
    """Escolhe no <select> a primeira opcao cujo texto contem 'trecho'."""
    opcoes = select.locator("option").all_inner_texts()
    for o in opcoes:
        if trecho.lower() in o.lower():
            select.select_option(label=o)
            return o
    raise RuntimeError(f"Nao achei a opcao '{trecho}'. Opcoes: {opcoes}")


def abrir_disciplinas(page):
    page.goto(URL_DISCIPLINAS, timeout=60000)
    page.wait_for_timeout(5000)
    # 1. Botao Adicionar
    page.locator("button:has-text('Adicionar'), button:has-text('Add'), a:has-text('Adicionar')").first.click(timeout=30000)
    page.wait_for_timeout(3000)
    # 2. Filtros: Tipo e Grupo
    selects = page.locator("select:visible")
    selects.first.wait_for(timeout=30000)
    tipo = _escolher_opcao(page, selects.nth(0), FILTRO_TIPO)
    page.wait_for_timeout(2500)  # o Grupo carrega depois do Tipo
    grupo = _escolher_opcao(page, page.locator("select:visible").nth(1), FILTRO_GRUPO)
    log(f"Filtros: Tipo='{tipo}' | Grupo='{grupo}'")
    # 3. Obrigatorio marcado
    chk = page.locator("xpath=//*[normalize-space()='Obrigatório' or normalize-space()='Mandatory' or normalize-space()='Required']/following::input[@type='checkbox'][1]")
    try:
        if chk.count() and not chk.first.is_checked():
            chk.first.check(force=True)
    except Exception as e:
        log(f"Aviso: nao consegui marcar 'Obrigatório' ({e})")
    # 4. Buscar
    page.locator("button:has-text('Buscar'), button:has-text('Search')").first.click(timeout=15000)
    page.wait_for_timeout(5000)


def texto_da_linha(page, nome):
    """Retorna o texto do menor elemento 'linha' que contém o nome da disciplina."""
    for sel in SELETORES_LINHA:
        loc = page.locator(f"{sel}:has-text('{nome}')")
        n = loc.count()
        if n == 0:
            continue
        txt = loc.nth(n - 1).inner_text().strip()  # o último é o mais interno
        if txt and len(txt) < 2000:
            return re.sub(r"\s+", " ", txt)
    return None


def ler_vagas(texto):
    for p in PADROES_VAGAS:
        m = re.search(p, texto, flags=re.IGNORECASE)
        if m:
            return int(m.group(1))
    return None


def verificar(page):
    resultados = {}
    for nome in DISCIPLINAS:
        txt = texto_da_linha(page, nome)
        resultados[nome] = (txt, ler_vagas(txt) if txt else None)
    return resultados


def carregar_estado():
    try:
        with open(ARQ_ESTADO, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"com_vaga": [], "erros_seguidos": 0, "avisou_erro": False, "teste_enviado": False}


def salvar_estado(e):
    with open(ARQ_ESTADO, "w", encoding="utf-8") as f:
        json.dump(e, f, ensure_ascii=False, indent=2)


def uma_verificacao():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)  # roda numa tela virtual (xvfb)
        page = browser.new_page(locale="pt-BR", viewport={"width": 1366, "height": 900},
                                user_agent=UA, extra_http_headers={"Accept-Language": "pt-BR,pt;q=0.9"})
        try:
            fazer_login(page)
            abrir_disciplinas(page)
            return verificar(page)
        except Exception:
            try:
                page.screenshot(path="erro_rodada.png", full_page=True)
            except Exception:
                pass
            raise
        finally:
            browser.close()


def main():
    estado = carregar_estado()
    if os.environ.get("MODO_TESTE") == "1" or not estado.get("teste_enviado"):
        enviar_email("Monitor de vagas na NUVEM iniciado",
                     "O monitor esta rodando no GitHub, mesmo com seu computador desligado.\n"
                     "Monitorando: " + ", ".join(DISCIPLINAS))
        estado["teste_enviado"] = True
    fim = time.time() + DURACAO_MIN * 60
    while True:
        try:
            res = uma_verificacao()
            estado["erros_seguidos"] = 0
            if estado.get("avisou_erro"):
                enviar_email("Monitor de vagas voltou a funcionar", "Tudo certo de novo.")
                estado["avisou_erro"] = False
            com_vaga = set(estado.get("com_vaga", []))
            for nome, (txt, _) in res.items():
                tem = txt is not None
                log(f"{nome}: {'TEM VAGA!' if tem else 'cheia (nao aparece)'}")
                if tem and nome not in com_vaga:
                    enviar_email(f"VAGA ABERTA: {nome}",
                                 f"A eletiva {nome} apareceu na lista do SGA - tem vaga!\n\n"
                                 f"Corre: {URL_DISCIPLINAS}\n"
                                 f"(Adicionar > Habilitacao / GRUPO DE ELETIVAS > Buscar)\n\n"
                                 f"Linha lida: {txt}")
                    com_vaga.add(nome)
                elif not tem:
                    com_vaga.discard(nome)
            estado["com_vaga"] = sorted(com_vaga)
        except Exception as e:
            estado["erros_seguidos"] = estado.get("erros_seguidos", 0) + 1
            log(f"Erro nesta rodada ({estado['erros_seguidos']} seguidos): {e}")
            if estado["erros_seguidos"] >= 5 and not estado.get("avisou_erro"):
                enviar_email("ATENCAO: monitor de vagas com erro",
                             f"O monitor falhou {estado['erros_seguidos']} vezes seguidas.\n"
                             f"Ultimo erro: {e}\n\nConfira se sua senha do SGA mudou.")
                estado["avisou_erro"] = True
        salvar_estado(estado)
        if time.time() + INTERVALO_SEGUNDOS > fim:
            break
        espera = INTERVALO_SEGUNDOS + random.randint(0, 30)
        log(f"Proxima verificacao em {espera}s")
        time.sleep(espera)
    log("Fim desta execucao. O GitHub inicia a proxima automaticamente.")


if __name__ == "__main__":
    main()
