#!/usr/bin/env python3
import json
import logging
import ssl
from typing import Any, Dict, List, Optional
import httpx
import truststore
from mcp.server.fastmcp import FastMCP
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

_TOKEN_NOTE = "reviewboard-mcp"


class ReviewBoardConfig(BaseSettings):
    base_url: str = Field(description="ReviewBoard instance URL (e.g. https://reviewboard.example.com)")
    username: str = Field(description="ReviewBoard username")
    password: str = Field(description="ReviewBoard password")
    ca_bundle: Optional[str] = Field(None, description="Path to a CA certificate file (.crt) for SSL verification")

    model_config = SettingsConfigDict(
        validate_assignment=True,
        case_sensitive=True,
        env_file=".env",
        env_file_encoding="utf-8",
        extra="allow",
    )


settings = ReviewBoardConfig()


class ReviewBoardClient:
    """Client for interacting with ReviewBoard REST API v2"""

    def __init__(self, config: ReviewBoardConfig):
        self.base_url = config.base_url.rstrip("/")
        self.api_url = f"{self.base_url}/api"
        self.username = config.username
        self._token: Optional[str] = None
        self._basic_auth = (config.username, config.password)
        # Use the OS (Windows) certificate store via truststore so that
        # corporate / GoDaddy certs trusted in the browser work here too.
        ssl_ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if config.ca_bundle:
            ssl_ctx.load_verify_locations(cafile=config.ca_bundle)
        self._verify: Any = ssl_ctx

    async def _ensure_token(self) -> None:
        """Authenticates with username/password and retrieves or creates an API token."""
        if self._token:
            return

        logger.info(f"Buscando token da API para o usuário '{self.username}'...")
        token_url = f"{self.api_url}/users/{self.username}/api-tokens/"
        headers = {"Accept": "application/json"}

        async with httpx.AsyncClient(verify=self._verify) as client:
            response = await client.get(token_url, headers=headers, auth=self._basic_auth)
            response.raise_for_status()
            data = response.json()

        tokens = data.get("api_tokens", [])
        existing = next((t for t in tokens if t.get("note") == _TOKEN_NOTE), None)

        if existing:
            self._token = existing["token"]
            logger.info("Token existente encontrado e reutilizado.")
        else:
            logger.info("Criando novo token de API...")
            async with httpx.AsyncClient(verify=self._verify) as client:
                response = await client.post(
                    token_url,
                    headers=headers,
                    auth=self._basic_auth,
                    data={"note": _TOKEN_NOTE, "policy": "{}"},
                )
                response.raise_for_status()
                self._token = response.json()["api_token"]["token"]
            logger.info("Novo token criado com sucesso.")

    @property
    def _auth_headers(self) -> Dict[str, str]:
        return {
            "Accept": "application/json",
            "Authorization": f"token {self._token}",
        }

    async def get(self, path: str, params: Optional[Dict] = None) -> Dict[str, Any]:
        await self._ensure_token()
        url = f"{self.api_url}{path}"
        async with httpx.AsyncClient(verify=self._verify) as client:
            response = await client.get(url, headers=self._auth_headers, params=params or {})
            response.raise_for_status()
            return response.json()


server = FastMCP("reviewboard-mcp", port=9001, host="0.0.0.0")
rb_client: Optional[ReviewBoardClient] = None


@server.prompt()
async def reviewboard_assistant() -> str:
    """
    ReviewBoard MCP Server Assistant

    Use este prompt para guiar o assistente no uso eficiente das ferramentas.
    Para obter review requests de um usuário, utilize list_review_requests com from_user ou to_users.
    Para ler comentários e issues de um review request, utilize list_all_diff_comments com o review_request_id.
    Para informações do usuário autenticado, utilize get_session.
    """
    return """Você é um assistente especializado em ReviewBoard que tem acesso a ferramentas para consultar a plataforma de revisão de código.

## FERRAMENTAS DISPONÍVEIS:

### 👤 SESSÃO:
- **get_session**: Usuário autenticado atual (útil para descobrir username/ID)

### 📋 REVIEW REQUESTS:
- **list_review_requests**: Lista review requests com filtros (status, autor, revisor, repositório)
- **get_review_request**: Detalhes completos de um review request específico

### 🔍 REVIEWS, COMENTÁRIOS E ISSUES:
- **list_reviews**: Lista reviews de um review request — inclui ship-its, aprovações e feedback geral
- **list_diff_comments**: Lista comentários de código de um review específico
- **list_general_comments**: Lista comentários gerais (não de código) de um review específico
- **list_all_diff_comments**: Lista TODOS os comentários de código de um review request, agregando todos os reviews — ideal para ver todas as issues abertas de uma vez
- **list_review_replies**: Lista respostas a um review (inclui threads de discussão)

### 📁 DIFFS E ARQUIVOS:
- **list_diffs**: Lista revisões de diff de um review request
- **list_diff_files**: Lista arquivos alterados em um diff específico

### 🏗️ ESTRUTURA:
- **list_repositories**: Lista repositórios disponíveis
- **list_groups**: Lista grupos de revisão

## DIRETRIZES IMPORTANTES:

### ✅ BOAS PRÁTICAS:
1. **Para ver seus review requests**: Use `list_review_requests` com `from_user`
2. **Para ver o que precisa revisar**: Use `list_review_requests` com `to_users` e `status=pending`
3. **Para contar ship-its**: Use `list_reviews` e filtre por `ship_it=true`
4. **Para ver todas as issues abertas**: Use `list_all_diff_comments` com `issue_status=open`
5. **Para entender threads de discussão**: Use `list_review_replies` para ver as respostas aos comentários

### 📝 VALORES DE STATUS DE ISSUE:
- `open`: issue aberta, ainda precisa ser resolvida
- `resolved`: issue marcada como resolvida pelo autor
- `dropped`: issue descartada/ignorada
- `verifying-resolved`: aguardando confirmação de resolução
- `verifying-dropped`: aguardando confirmação de descarte

### 📝 VALORES DE STATUS DO REVIEW REQUEST:
- `pending`: aberto, aguardando revisão
- `submitted`: integrado/concluído
- `discarded`: cancelado

### 🎯 FLUXO RECOMENDADO:
1. **Identificar usuário**: `get_session`
2. **Ver pendências**: `list_review_requests` com `to_users` e `status=pending`
3. **Analisar um request**: `get_review_request` → `list_reviews`
4. **Ver issues abertas**: `list_all_diff_comments` com `issue_status=open`
5. **Ler threads de discussão**: `list_review_replies` por review

Seja preciso e eficiente. Este servidor é somente de leitura."""


def init_client():
    global rb_client
    base_url = settings.base_url
    username = settings.username
    password = settings.password
    if not base_url:
        raise ValueError("base_url não encontrado no ambiente")
    if not username or not password:
        raise ValueError("username e password são obrigatórios")
    rb_client = ReviewBoardClient(ReviewBoardConfig(base_url=base_url, username=username, password=password))
    logger.info(f"ReviewBoard client inicializado para {base_url}")


# ─── TOOLS ─────────────────────────────────────────────────────────────────────

@server.tool(description="Obtém informações da sessão e do usuário autenticado - READ ONLY")
async def get_session() -> str:
    """
    Retorna informações do usuário atualmente autenticado.

    Útil para descobrir o username e ID do usuário logado antes de filtrar
    review requests por from_user ou to_users.
    """
    if not rb_client:
        init_client()

    result = await rb_client.get("/session/")
    return json.dumps(result, indent=2)


@server.tool(description="Lista review requests do ReviewBoard - READ ONLY")
async def list_review_requests(
    status: Optional[str] = None,
    from_user: Optional[str] = None,
    to_users: Optional[str] = None,
    repository_id: Optional[int] = None,
    ship_it: Optional[bool] = None,
    max_results: int = 25,
) -> str:
    """
    Lista review requests com filtros opcionais.

    Args:
        status: "pending" (aberto), "submitted" (integrado), "discarded" (cancelado).
                Sem valor = todos os status.
        from_user: Username do autor (quem submeteu o código).
        to_users: Username do revisor — retorna requests onde este usuário está como revisor.
        repository_id: Filtra por ID do repositório (obtenha via list_repositories).
        ship_it: True = somente com ship-it. False = somente sem ship-it.
        max_results: Máximo de resultados (padrão 25).
    """
    if not rb_client:
        init_client()

    params: Dict[str, Any] = {"max-results": max_results}
    if status:
        params["status"] = status
    if from_user:
        params["from-user"] = from_user
    if to_users:
        params["to-users"] = to_users
    if repository_id:
        params["repository"] = repository_id
    if ship_it is not None:
        params["ship-it"] = "1" if ship_it else "0"

    result = await rb_client.get("/review-requests/", params=params)
    return json.dumps(result, indent=2)


@server.tool(description="Obtém detalhes de um review request específico - READ ONLY")
async def get_review_request(review_request_id: int) -> str:
    """
    Retorna detalhes completos de um review request pelo seu ID.

    Inclui summary, descrição, status, submitter, revisores designados,
    grupos, repositório e bugs associados.

    Args:
        review_request_id: ID numérico do review request.
    """
    if not rb_client:
        init_client()

    result = await rb_client.get(f"/review-requests/{review_request_id}/")
    return json.dumps(result, indent=2)


@server.tool(description="Lista reviews de um review request — inclui ship-its e feedback geral - READ ONLY")
async def list_reviews(
    review_request_id: int,
    max_results: int = 50,
) -> str:
    """
    Lista todos os reviews (avaliações) de um review request.

    Cada review representa uma rodada de feedback de um revisor.
    Use para contar ship-its, ver aprovações ou ler o texto geral da revisão.

    Args:
        review_request_id: ID do review request.
        max_results: Máximo de reviews a retornar (padrão 50).

    Campos relevantes na resposta:
        - id: ID do review (use em list_diff_comments, list_general_comments, list_review_replies)
        - ship_it: true = revisor aprovou o código
        - body_top / body_bottom: texto geral do review
        - links.user.title: username do revisor
        - public: false = ainda em rascunho
        - timestamp: data/hora
    """
    if not rb_client:
        init_client()

    result = await rb_client.get(
        f"/review-requests/{review_request_id}/reviews/",
        params={"max-results": max_results},
    )
    return json.dumps(result, indent=2)


@server.tool(description="Lista comentários de código (diff comments) de um review específico - READ ONLY")
async def list_diff_comments(
    review_request_id: int,
    review_id: int,
    max_results: int = 100,
) -> str:
    """
    Lista os comentários em linhas de código de um review específico.

    Para ver comentários de TODOS os reviews de uma vez, prefira list_all_diff_comments.

    Args:
        review_request_id: ID do review request.
        review_id: ID do review (obtido via list_reviews).
        max_results: Máximo de comentários (padrão 100).

    Campos relevantes:
        - text: texto do comentário
        - first_line / num_lines: localização no arquivo
        - links.filediff.href: arquivo comentado
        - links.user.title: quem comentou
        - issue_opened: se gerou uma issue
        - issue_status: "open", "resolved", "dropped", "verifying-resolved", "verifying-dropped"
        - timestamp: data/hora
    """
    if not rb_client:
        init_client()

    result = await rb_client.get(
        f"/review-requests/{review_request_id}/reviews/{review_id}/diff-comments/",
        params={"max-results": max_results},
    )
    return json.dumps(result, indent=2)


@server.tool(description="Lista comentários gerais (não de código) de um review específico - READ ONLY")
async def list_general_comments(
    review_request_id: int,
    review_id: int,
    max_results: int = 50,
) -> str:
    """
    Lista comentários gerais de um review — comentários não vinculados a linhas de código.

    Args:
        review_request_id: ID do review request.
        review_id: ID do review (obtido via list_reviews).
        max_results: Máximo de comentários (padrão 50).

    Campos relevantes:
        - text: texto do comentário
        - links.user.title: quem comentou
        - issue_opened: se gerou uma issue
        - issue_status: status da issue
        - timestamp: data/hora
    """
    if not rb_client:
        init_client()

    result = await rb_client.get(
        f"/review-requests/{review_request_id}/reviews/{review_id}/general-comments/",
        params={"max-results": max_results},
    )
    return json.dumps(result, indent=2)


@server.tool(description="Agrega TODOS os comentários de código de um review request, de todos os reviews - READ ONLY")
async def list_all_diff_comments(
    review_request_id: int,
    issue_status: Optional[str] = None,
    max_results_per_review: int = 100,
) -> str:
    """
    Agrega todos os comentários de código de um review request, percorrendo todos os reviews.

    Ideal para ter uma visão completa de todas as issues e comentários sem precisar
    saber os IDs individuais de cada review.

    Args:
        review_request_id: ID do review request.
        issue_status: Filtra por status de issue (aplicado localmente após busca):
            - "open": somente issues abertas
            - "resolved": somente issues resolvidas
            - "dropped": somente issues descartadas
            - None: todos os comentários (com e sem issue)
        max_results_per_review: Máximo de comentários por review (padrão 100).

    Retorna um objeto com:
        - total_reviews: total de reviews encontrados
        - total_comments: total de comentários após filtro
        - comments: lista de comentários com review_id e reviewer incluídos
    """
    if not rb_client:
        init_client()

    reviews_data = await rb_client.get(
        f"/review-requests/{review_request_id}/reviews/",
        params={"max-results": 200},
    )
    reviews = reviews_data.get("reviews", [])

    all_comments = []
    for review in reviews:
        review_id = review["id"]
        reviewer = review.get("links", {}).get("user", {}).get("title", "unknown")

        comments_data = await rb_client.get(
            f"/review-requests/{review_request_id}/reviews/{review_id}/diff-comments/",
            params={"max-results": max_results_per_review},
        )
        for comment in comments_data.get("diff_comments", []):
            comment["_review_id"] = review_id
            comment["_reviewer"] = reviewer
            all_comments.append(comment)

    if issue_status:
        all_comments = [
            c for c in all_comments
            if c.get("issue_opened") and c.get("issue_status") == issue_status
        ]

    result = {
        "total_reviews": len(reviews),
        "total_comments": len(all_comments),
        "comments": all_comments,
    }
    return json.dumps(result, indent=2)


@server.tool(description="Lista respostas (replies) a um review — threads de discussão - READ ONLY")
async def list_review_replies(
    review_request_id: int,
    review_id: int,
    max_results: int = 50,
) -> str:
    """
    Lista as respostas a um review específico, incluindo os diff comments de cada resposta.

    Útil para acompanhar threads de discussão onde o autor respondeu a comentários do revisor.

    Args:
        review_request_id: ID do review request.
        review_id: ID do review original (obtido via list_reviews).
        max_results: Máximo de replies (padrão 50).

    Retorna as replies com seus diff comments embutidos em `_diff_comments`.
    Campos relevantes por reply:
        - id: ID da reply
        - links.user.title: quem respondeu
        - body_top / body_bottom: texto da resposta
        - public: se está publicada
        - timestamp: data/hora
        - _diff_comments: lista de comentários de código nesta resposta
    """
    if not rb_client:
        init_client()

    replies_data = await rb_client.get(
        f"/review-requests/{review_request_id}/reviews/{review_id}/replies/",
        params={"max-results": max_results},
    )
    replies = replies_data.get("replies", [])

    for reply in replies:
        reply_id = reply["id"]
        diff_comments_data = await rb_client.get(
            f"/review-requests/{review_request_id}/reviews/{review_id}/replies/{reply_id}/diff-comments/",
            params={"max-results": 100},
        )
        reply["_diff_comments"] = diff_comments_data.get("diff_comments", [])

    result = {
        "total_replies": len(replies),
        "replies": replies,
    }
    return json.dumps(result, indent=2)


@server.tool(description="Lista as revisões de diff (versões do código) de um review request - READ ONLY")
async def list_diffs(review_request_id: int) -> str:
    """
    Lista todas as versões de diff enviadas para um review request.

    Cada upload de código novo gera uma nova revisão. O diff com maior revision
    é a versão atual do código.

    Args:
        review_request_id: ID do review request.

    Campos relevantes:
        - id: ID do diff (use em list_diff_files)
        - revision: número sequencial da revisão (1, 2, 3...)
        - timestamp: data/hora do upload
    """
    if not rb_client:
        init_client()

    result = await rb_client.get(f"/review-requests/{review_request_id}/diffs/")
    return json.dumps(result, indent=2)


@server.tool(description="Lista arquivos alterados em um diff específico - READ ONLY")
async def list_diff_files(
    review_request_id: int,
    diff_id: int,
    max_results: int = 50,
) -> str:
    """
    Lista os arquivos alterados em uma revisão de diff.

    Args:
        review_request_id: ID do review request.
        diff_id: ID da revisão do diff (obtido via list_diffs).
        max_results: Máximo de arquivos (padrão 50).

    Campos relevantes:
        - id: filediff_id
        - source_file: caminho do arquivo
        - dest_file: novo caminho (se renomeado)
        - status: "modified", "added", "deleted", "moved"
    """
    if not rb_client:
        init_client()

    result = await rb_client.get(
        f"/review-requests/{review_request_id}/diffs/{diff_id}/files/",
        params={"max-results": max_results},
    )
    return json.dumps(result, indent=2)


@server.tool(description="Lista repositórios disponíveis no ReviewBoard - READ ONLY")
async def list_repositories(max_results: int = 50) -> str:
    """
    Lista todos os repositórios configurados no ReviewBoard.

    Args:
        max_results: Máximo de repositórios (padrão 50).

    Campos relevantes:
        - id: use como repository_id em list_review_requests
        - name: nome amigável
        - path: URL/caminho do repositório
        - tool: tipo (Git, Subversion, Mercurial...)
    """
    if not rb_client:
        init_client()

    result = await rb_client.get("/repositories/", params={"max-results": max_results})
    return json.dumps(result, indent=2)


@server.tool(description="Lista grupos de revisão do ReviewBoard - READ ONLY")
async def list_groups(max_results: int = 50) -> str:
    """
    Lista grupos de revisão disponíveis no ReviewBoard.

    Args:
        max_results: Máximo de grupos (padrão 50).

    Campos relevantes:
        - name: identificador do grupo
        - display_name: nome exibido na interface
        - mailing_list: email do grupo (se configurado)
    """
    if not rb_client:
        init_client()

    result = await rb_client.get("/groups/", params={"max-results": max_results})
    return json.dumps(result, indent=2)


def main():
    import sys

    try:
        init_client()
    except ValueError as e:
        logger.error(f"Falha ao inicializar ReviewBoard client: {e}")
        logger.info("Defina base_url, username e password no arquivo .env")
        sys.exit(1)

    server.run(transport="sse")


if __name__ == "__main__":
    main()
