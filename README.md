# API_Transcricao

## Autenticação JWT (um proprietário, sem banco de dados)

Todos os endpoints da API exigem um token JWT, exceto `POST /auth/login` e a interface/documentação Swagger. O token dura 30 minutos. A API lê as credenciais do arquivo local `api/.env`, que é ignorado pelo Git.

Preencha `api/.env` com seu e-mail, senha e uma chave JWT aleatória:

```dotenv
API_OWNER_EMAIL=seu-email
API_OWNER_PASSWORD="sua-senha"
API_JWT_SECRET=cole-aqui-uma-chave-aleatoria
```

Gere uma chave JWT no PowerShell e copie o resultado para `API_JWT_SECRET`:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

A aplicação transforma `API_OWNER_PASSWORD` em hash ao iniciar. O arquivo `.env` contém a senha em texto localmente; mantenha-o apenas na sua máquina e nunca o envie nem o adicione ao controle de versão. A chave JWT precisa ter pelo menos 32 bytes. Se a configuração estiver vazia, o login retorna `503` e os endpoints protegidos não são liberados.

Faça login enviando `POST /auth/login` com JSON:

```json
{
  "email": "seu-email",
  "password": "sua-senha"
}
```

Use o `access_token` retornado nas demais chamadas. O cabeçalho aceita o token puro ou com o prefixo `Bearer`:

```http
Authorization: <access_token>
```

No Swagger, use **Authorize** e informe somente o `access_token`. A documentação e o endpoint de login permanecem acessíveis sem autenticação.

### Executar pelo botão Run do VS Code

1. Execute **Configurar proprietário e iniciar API**. Na mesma janela, informe o e-mail e digite/confirme a senha nos prompts ocultos; a API inicia em seguida. A tarefa salva apenas o hash e a chave JWT em `api/.env`.
2. Em execuções futuras, use **Iniciar API (proprietário JWT salvo)**. A API carrega as configurações de `api/.env`.

Também é possível editar `api/.env` diretamente. Se trocar a senha ou precisar renovar a chave JWT, atualize esse arquivo ou execute novamente **Configurar proprietário e iniciar API**.