# ER Diagram — schema `default`

Gerado a partir de `schema.sql`.

```mermaid
erDiagram
    users {
        UUID id PK
        VARCHAR_200 name
        VARCHAR_200 email UK
    }

    orders {
        UUID id PK
        UUID user_id FK
        DECIMAL_10_2 total
    }

    users ||--o{ orders : "user_id"
```
