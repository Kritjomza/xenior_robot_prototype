# DeltaX ER Diagram

แผนภาพนี้อ้างอิง Supabase migrations ปัจจุบันใน `supabase/migrations/` โดยแสดงตารางที่จัดเก็บถาวร และความสัมพันธ์ตาม foreign key

```mermaid
erDiagram
    AUTH_USERS ||--o| PROFILES : "มีโปรไฟล์"
    AUTH_USERS ||--o{ ROBOT_PROJECTS : "เป็นเจ้าของ"
    ROBOT_PROJECTS ||--o{ PROJECT_REVISIONS : "มีเวอร์ชัน"
    AUTH_USERS ||--o{ PROJECT_REVISIONS : "สร้างเวอร์ชัน"
    AUTH_USERS ||--o{ ROBOT_RUNS : "สั่งรัน"
    ROBOT_PROJECTS o|--o{ ROBOT_RUNS : "ถูกใช้ในการรัน"
    PROJECT_REVISIONS o|--o{ ROBOT_RUNS : "อ้างอิงเวอร์ชัน"

    AUTH_USERS {
        uuid id PK
    }

    PROFILES {
        uuid id PK, FK
        text display_name
        text avatar_url
        text role
        timestamptz created_at
        timestamptz updated_at
    }

    ROBOT_PROJECTS {
        uuid id PK
        uuid owner_id FK
        varchar name
        text description
        project_source_type source_type
        jsonb blockly_workspace
        text dsl_source
        jsonb program_ir
        integer schema_version
        integer current_revision
        timestamptz created_at
        timestamptz updated_at
    }

    PROJECT_REVISIONS {
        uuid id PK
        uuid project_id FK
        uuid created_by FK
        integer revision_number
        varchar name
        project_source_type source_type
        jsonb blockly_workspace
        text dsl_source
        jsonb program_ir
        timestamptz created_at
    }

    ROBOT_RUNS {
        uuid id PK
        uuid project_id FK "nullable"
        uuid revision_id FK "nullable"
        uuid user_id FK
        robot_adapter_type adapter_type
        robot_run_status status
        timestamptz started_at
        timestamptz finished_at
        text error_code
        text error_message
    }
```

## หมายเหตุ

- `AUTH_USERS` เป็นตารางผู้ใช้ของ Supabase Auth; `PROFILES.id` ใช้ค่าเดียวกับ `AUTH_USERS.id` และลบโปรไฟล์ตามผู้ใช้
- `ROBOT_PROJECTS.owner_id` ระบุเจ้าของโปรเจกต์ และชื่อโปรเจกต์ไม่ซ้ำกันต่อเจ้าของ (ไม่สนตัวพิมพ์เล็ก/ใหญ่และช่องว่างหัวท้าย)
- `PROJECT_REVISIONS` เก็บ snapshot ของ source และ `program_ir` ในแต่ละเวอร์ชัน โดย `revision_number` ไม่ซ้ำกันภายในโปรเจกต์
- `ROBOT_RUNS.project_id` และ `revision_id` เป็น nullable เพื่อให้เก็บประวัติการรันได้แม้โปรเจกต์หรือ revision ต้นทางถูกลบ
- `source_type` มีค่า `blockly` หรือ `dsl`; `adapter_type` มีค่า `mock` หรือ `robodk`; `status` มีค่า `queued`, `running`, `completed`, `stopped` หรือ `failed`
- สถานะ Pi ที่เชื่อมต่อ, heartbeat และ ping/pong ปัจจุบันอยู่ในหน่วยความจำของ API ระหว่างทำงาน จึงไม่แสดงเป็น entity ใน ER diagram นี้
- Foreign key ของ `robot_runs.revision_id` และ `robot_runs.project_id` แยกจากกันใน schema; schema ไม่ได้บังคับว่า revision ที่อ้างถึงต้องเป็นของ project_id เดียวกัน
