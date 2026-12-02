"""API FastAPI para integração do Spring Boot com o ETL Python."""
import logging
import os
from typing import Any

import pandas as pd
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

import config  # carrega o .env
from analise import calcular
from limpeza import tratar
from main import obter_dashboard, processar_lote

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("analytics")

app = FastAPI(
    title="DataGear CTI — API de Analytics",
    summary="Tratamento, análise e consulta de dados de clientes.",
    description="""
API analítica do DataGear CTI. Recebe registros de clientes, padroniza e valida os dados,
calcula indicadores e insights e, no endpoint de ETL, persiste os registros válidos no PostgreSQL.

## Autenticação

`POST /etl` e `GET /dashboard` aceitam o cabeçalho `X-ETL-Key` quando `ETL_API_KEY`
está configurada no serviço. Se a variável estiver vazia, a chave não é exigida.

## Campos dos registros

As linhas usam os nomes de coluna da planilha: `codigo_cliente`, `nome_cliente`,
`consultor`, `segmento`, `nivel_cliente`, `faturamento_anual`,
`servicos_contratados`, `status`, `data_contratacao`, `cidade` e `uf`.
Também são aceitos nomes camelCase, como `codigoCliente`. Datas aceitas: `AAAA-MM-DD`
ou `DD/MM/AAAA`; serviços devem ser separados por ponto e vírgula.

Consulte os exemplos de cada operação abaixo. A documentação OpenAPI também está em `/openapi.json`.
""",
    version="1.0.0",
    contact={"name": "DataGear CTI"},
    openapi_tags=[
        {"name": "Sistema", "description": "Verificação de disponibilidade."},
        {"name": "ETL", "description": "Validação, análise e persistência de registros."},
        {"name": "Dashboard", "description": "Indicadores calculados a partir dos dados persistidos."},
        {"name": "Teste", "description": "Prévia da análise sem conexão ou gravação no banco."},
    ],
)
_engine = None


class Pedido(BaseModel):
    """Lote enviado ao processo de ETL."""

    model_config = {
        "json_schema_extra": {
            "examples": [{
                "loteId": 12,
                "recebidas": 2,
                "linhas": [
                    {
                        "codigoCliente": "CTI001",
                        "nomeCliente": "Metalúrgica Horizonte",
                        "consultor": "Ana Souza",
                        "segmento": "Indústria",
                        "nivelCliente": "A",
                        "faturamentoAnual": 1850000,
                        "servicosContratados": "Internet Dedicada;Firewall",
                        "status": "Ativo",
                        "dataContratacao": "2025-01-15",
                        "cidade": "Campinas",
                        "uf": "SP",
                    }
                ],
            }]
        }
    }

    loteId: int | None = Field(default=None, description="Identificador opcional do lote, mantido para compatibilidade com o Java.")
    recebidas: int | None = Field(default=None, ge=0, description="Quantidade original de linhas recebidas; por padrão, usa o tamanho de `linhas`.")
    linhas: list[dict[str, Any]] = Field(..., min_length=1, description="Registros de clientes a validar e processar.")


def _engine_azure():
    global _engine
    if _engine is None:
        import banco
        _engine = banco.criar_engine()
    return _engine


@app.get("/saude", tags=["Sistema"], summary="Verificar disponibilidade", description="Retorna um status simples para monitoramento da API.")
def saude() -> dict:
    return {"status": "ok"}


@app.post(
    "/etl",
    tags=["ETL"],
    summary="Processar lote de clientes",
    description="Recebe um objeto com `linhas` e executa limpeza, validação, cálculo de indicadores e gravação dos clientes válidos e insights no PostgreSQL.",
    responses={
        401: {"description": "Cabeçalho X-ETL-Key ausente ou inválido quando a chave está configurada."},
        422: {"description": "Corpo inválido, lote vazio ou dados que não podem ser processados."},
        500: {"description": "Falha durante o ETL ou no acesso ao banco."},
    },
)
def etl(
    pedido: Pedido,
    x_etl_key: str | None = Header(default=None, description="Chave compartilhada do ETL, exigida somente quando ETL_API_KEY estiver configurada."),
) -> dict:
    """Valida, padroniza, analisa e persiste as linhas válidas no PostgreSQL.

    Linhas inválidas são listadas no bloco `qualidade` da resposta. Se todas forem
    inválidas, o resumo de qualidade é retornado sem gravar clientes.
    """
    chave = os.getenv("ETL_API_KEY", "").strip()
    if chave and x_etl_key != chave:
        raise HTTPException(status_code=401, detail="Chave do ETL inválida.")
    if not pedido.linhas:
        raise HTTPException(
            status_code=422,
            detail="Nenhuma linha foi enviada para o ETL.",
        )

    try:
        payload = processar_lote(
            engine=_engine_azure(),
            linhas=pedido.linhas,
            recebidas=pedido.recebidas,
        )
        return {"ok": True, "loteId": pedido.loteId, "resultado": payload}
    except ValueError as erro:
        raise HTTPException(status_code=422, detail=str(erro)) from erro
    except Exception as erro:
        log.exception("Falha durante o ETL")
        raise HTTPException(
            status_code=500,
            detail="Falha no ETL. Confira o log do serviço Python.",
        ) from erro


@app.get(
    "/dashboard",
    tags=["Dashboard"],
    summary="Consultar indicadores do dashboard",
    description="Lê os clientes persistidos e recalcula os indicadores e insights.",
    responses={
        401: {"description": "Cabeçalho X-ETL-Key ausente ou inválido quando a chave está configurada."},
        422: {"description": "Ainda não há clientes válidos persistidos para montar o dashboard."},
        500: {"description": "Falha ao consultar o banco ou gerar o dashboard."},
    },
)
def dashboard(
    x_etl_key: str | None = Header(default=None, description="Chave compartilhada do ETL, exigida somente quando ETL_API_KEY estiver configurada."),
) -> dict:
    """Gera indicadores a partir dos clientes salvos no banco pelo ETL."""
    chave = os.getenv("ETL_API_KEY", "").strip()
    if chave and x_etl_key != chave:
        raise HTTPException(status_code=401, detail="Chave do ETL inválida.")

    try:
        return obter_dashboard(_engine_azure())
    except ValueError as erro:
        raise HTTPException(status_code=422, detail=str(erro)) from erro
    except Exception as erro:
        log.exception("Falha ao gerar dashboard")
        raise HTTPException(
            status_code=500,
            detail="Falha ao gerar o dashboard. Confira o log do serviço Python.",
        ) from erro


@app.post(
    "/testar",
    tags=["Teste"],
    summary="Pré-visualizar limpeza e análise",
    description="Recebe diretamente uma lista de registros e retorna o resultado da análise sem conectar ou gravar no banco.",
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "examples": {
                        "clientes": {
                            "summary": "Uma linha de cliente",
                            "value": [
                                {
                                    "codigoCliente": "CTI001",
                                    "nomeCliente": "Metalúrgica Horizonte",
                                    "consultor": "Ana Souza",
                                    "segmento": "Indústria",
                                    "nivelCliente": "A",
                                    "faturamentoAnual": 1850000,
                                    "servicosContratados": "Internet Dedicada;Firewall",
                                    "status": "Ativo",
                                    "dataContratacao": "2025-01-15",
                                    "cidade": "Campinas",
                                    "uf": "SP",
                                }
                            ],
                        }
                    }
                }
            }
        }
    },
)
def testar(linhas: list[dict[str, Any]]) -> dict:
    """Executa limpeza e análise sem conectar nem gravar no banco."""
    if not linhas:
        raise HTTPException(status_code=422, detail="Envie pelo menos uma linha.")
    resultado = tratar(pd.DataFrame(linhas).astype(object))
    if resultado.tratado.empty:
        raise HTTPException(
            status_code=422,
            detail="Nenhuma linha passou pelas validações.",
        )
    return calcular(resultado, len(linhas))
