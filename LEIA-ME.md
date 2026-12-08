# Monitor de vagas Insper (nuvem)

Roda sozinho no GitHub Actions a cada poucos minutos e manda e-mail quando uma eletiva abre vaga.
Dados pessoais ficam nos Secrets do repositório: SGA_USUARIO, SGA_SENHA, EMAIL_REMETENTE, EMAIL_SENHA_APP.
Para trocar as eletivas, edite a lista DISCIPLINAS em monitor_nuvem.py.
Para parar, vá em Actions > Monitor de vagas Insper > ... > Disable workflow.
