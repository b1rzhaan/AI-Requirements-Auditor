# Архитектура реализованного контура

CLI и FastAPI используют одно ядро Python. Профиль `core` проверяет отдельные требования и документ целиком. `multi` добавляет отдельные стадии анализа противоречий, нормативного контекста, сценариев, бизнес-пробелов и проверки доказательств.

```mermaid
flowchart LR
    Next["Next.js и TypeScript"] -->|локальный API прокси| API["FastAPI"]
    API --> DB[("SQLite или PostgreSQL")]
    API --> Worker["Очередь аудитов"]
    CLI["CLI"] --> Engine["Orchestrator"]
    Worker --> Engine
    Engine --> Parser["PDF и Markdown"]
    Parser --> Document["Document Analyzer"]
    Document --> Quality["Quality Agent"]
    Document --> Conflicts["Contradiction Agent"]
    Document --> Knowledge["Banking Knowledge Agent"]
    Conflicts --> Rules["Rule Engine"]
    Knowledge --> Catalog["Версионированный каталог RFC"]
    Conflicts --> Scenario["Scenario Simulation Agent"]
    Scenario --> Business["AI Business Analyst"]
    Quality --> Evidence["Evidence Verification Agent"]
    Business --> Evidence
    Evidence --> Gemini["Основная LLM"]
    Evidence --> Groq["Groq или Claude при наличии ключа"]
    Evidence --> Graph["Граф, сравнение, ручное решение"]
    Graph --> Reports["Markdown и JSON"]
    Reports --> DB
```

```mermaid
sequenceDiagram
    participant D as Документ
    participant O as Оркестратор
    participant P as Основная модель
    participant V as Независимая модель
    participant H as Аналитик
    D->>O: Исходные блоки и локаторы
    O->>P: Извлечение, качество и кандидаты
    O->>O: Дословная сверка, правила и сценарии
    alt Проверяющий провайдер настроен
        O->>V: На раунде 0 только класс, ID и оригинальные цитаты
        V-->>O: Независимый вердикт
        loop Не более двух дополнительных раундов при расхождении
            O->>P: Оригинал с дополнительным контекстом
            O->>V: Оригинал с дополнительным контекстом
            P-->>O: Вердикт
            V-->>O: Вердикт
        end
    else Ключ отсутствует
        O->>O: Независимая проверка получает not_checked
    end
    O->>H: Неразрешённые замечания и точные доказательства
    H-->>O: Отдельное ручное решение
```

Исполнение узлов выражено в Python. Зависимости последовательны, схема возвращаемых данных типизирована, прогресс передаётся в API. Дополнительный движок графового выполнения не требуется для текущего контура. Граф требований строится отдельно от потока исполнения и служит для анализа изменений.

## Границы проверки

- Каталог использует версионированные выдержки смысла разделов RFC 9110 и RFC 8259 со ссылками на оригинал. Для банковских норм и ISO/IEEE без разрешённых источников выводится `not_checked`.
- Сценарный вычислитель проверяет извлекаемые ограниченные правила и переходы. Он не вызывает банковские системы или API из проверяемого ТЗ.
- Модельные замечания без независимой проверки попадают в очередь. Подтверждённые локальными правилами замечания содержат явную отметку о детерминированном способе проверки.
- HTTP-сервис запускается в локальном однорабочем контуре. SQLite проверена фактическими прогонами. На PostgreSQL 18.3 через SQLAlchemy и psycopg проверены импорт реальных отчётов, очередь, чтение доказательств и экспорт. Хранилище выбирается через `DATABASE_URL`.

[Семантика HTTP](https://www.rfc-editor.org/rfc/rfc9110.html) · [JSON](https://www.rfc-editor.org/rfc/rfc8259.html)
