# AGENTS.md — Arsitektur Multi-Agent DeployBuddy

Dokumen ini adalah kontrak teknis untuk siapa pun (manusia atau agentic coding
agent) yang membangun modul-modul DeployBuddy. Dua subsistem utama:

1. **DeployBuddy Intelligence** — menghasilkan rekomendasi & Blueprint.
2. **DeployBuddy Deploy Agent** — mengeksekusi Blueprint menjadi deployment nyata.

Kontrak di antara keduanya adalah satu objek: **DeployBuddy Blueprint (JSON)**.
Selama Blueprint valid terhadap skema yang disepakati, kedua subsistem bisa
dikembangkan dan di-deploy secara independen.

---

## 1. Alur Umum (High-Level Flow)

```
User Prompt
   -> Repository Analyzer
   -> Context Builder (Requirement + Repo Info + Knowledge Base + Previous Blueprint)
   -> Prompt Composer
   -> LLM (satu request)
   -> Structured Response (Chat, Architecture, Visualization, Cost, Blueprint)
        -> (opsional, jika user setuju) diserahkan ke Deploy Agent
Deploy Agent:
   Blueprint -> Parser -> Planner -> Execution Pipeline -> Provider Adapter
        -> Health Checker -> Deployment Report -> Chat Timeline / Status
```

Prinsip desain: **satu LLM call per siklus rekomendasi**. Semua agent sebelum
LLM bertugas menyiapkan konteks berkualitas tinggi; semua proses sesudah LLM
bertugas memvalidasi, memvisualisasikan, dan (jika diminta) mengeksekusi
output-nya. LLM tidak dipanggil berulang-ulang dalam satu siklus — ini menjaga
konsistensi dan biaya.

---

## 2. Sub-Agent: DeployBuddy Intelligence

### 2.1 Repository Analyzer
**Peran:** Automated Stack Detector.
**Input:** URL repository publik (GitHub App auth) atau file upload terbatas.
**Proses:**
- Membaca metadata dependency (`package.json`, `go.mod`, `requirements.txt`,
  `pom.xml`, dll).
- Membangun dependency graph untuk mengidentifikasi framework, database, dan
  pola arsitektur (stateless vs stateful).
- Mendeteksi lapisan aplikasi: frontend, backend, database, service pendukung.
**Output:** `RepoContext` — objek terkunci berisi stack terverifikasi. Objek
ini **tidak boleh diubah** oleh agent manapun setelah tahap ini; ia adalah
sumber kebenaran untuk mencegah halusinasi tech stack di langkah berikutnya.
**Guardrail:** Jika metadata tidak cukup untuk menyimpulkan stack dengan
percaya diri, tandai sebagai `incomplete` dan minta klarifikasi user —
jangan menebak.

### 2.2 Context Builder
**Peran:** Menggabungkan seluruh input mentah menjadi satu konteks siap pakai
untuk LLM.
**Input:**
- `RepoContext` (dari Repository Analyzer)
- `UserRequirement` — budget, target CCU, lokasi target user, jenis service
  yang akan di-deploy
- `KnowledgeBase` (RAG) — data provider, harga, kapabilitas, region
- `PreviousBlueprint` (opsional) — untuk sesi lanjutan/iterasi
**Output:** `ComposedContext`, siap dikirim ke Prompt Composer.
**Guardrail:** Tidak melakukan reasoning arsitektur di sini — murni agregasi
dan normalisasi data.

### 2.3 Architecture Profiler & Recommender (logic layer)
**Peran:** Algoritma deterministik yang memetakan `RepoContext` + profil user
→ satu opsi arsitektur utama yang direkomendasikan (serverless, container,
orkestrasi penuh/Kubernetes, dsb).
**Catatan:** Bisa berjalan sebagai modul logic terpisah sebelum prompt
composer, atau sebagai instruksi eksplisit di dalam prompt ke LLM — tapi
hasil akhirnya harus **satu rekomendasi utama**, bukan daftar opsi tanpa arah,
didampingi Provider Comparison Matrix sebagai pembanding.

### 2.4 Prompt Composer
**Peran:** Merangkai `ComposedContext` menjadi prompt final untuk LLM,
termasuk instruksi format output (skema JSON wajib).
**Output:** Prompt final (system + user context).
**Guardrail:** Prompt harus secara eksplisit mengunci stack dari `RepoContext`
sehingga LLM dilarang berasumsi framework/bahasa di luar yang terdeteksi.

### 2.5 LLM Core
**Peran:** Satu request yang menghasilkan seluruh output terstruktur
sekaligus.
**Output wajib (Structured Response / JSON):**
- `chat_response` — penjelasan naratif ke user
- `architecture_recommendation` — arsitektur + alasan
- `visualization_data` — data untuk diagram arsitektur
- `cost_estimation` — breakdown biaya termasuk biaya tersembunyi
- `deploybuddy_blueprint` — lihat skema di bagian 4
**Guardrail:** Response wajib valid JSON sesuai skema; response yang gagal
divalidasi harus ditolak dan diminta ulang (retry), bukan diteruskan mentah
ke user.

### 2.6 FinOps / Cost Estimator
**Peran:** Modul pendukung LLM Core untuk menghitung biaya berbasis data
harga resmi (API harga provider, distandarisasi lewat FinOps FOCUS) atau data
sintetis internal.
**Output:** Angka biaya per komponen (compute, storage, egress bandwidth, IP
publik, database) — bukan hanya total agregat, supaya user paham dari mana
biaya berasal.

### 2.7 IaC & Config Generator
**Peran:** Menghasilkan file konfigurasi siap pakai berdasarkan arsitektur
terpilih: Dockerfile, docker-compose.yml, GitHub Actions workflow, atau
Terraform dasar. Bisa juga memakai Cloud Native Buildpacks (CNB) agar user
tidak wajib menulis Dockerfile manual.
**Output:** Kumpulan file/config yang bisa diunduh dan langsung dimasukkan ke
repository user.

### 2.8 Blueprint Persistence
**Peran:** Menyimpan hasil rekomendasi (Blueprint + histori percakapan) agar
bisa dilihat kembali dan dijadikan `PreviousBlueprint` pada sesi lanjutan.

---

## 3. Sub-Agent: DeployBuddy Deploy Agent

Bagian ini didokumentasikan agar tim Intelligence tahu kontrak yang harus
dipenuhi Blueprint, meskipun implementasinya di luar scope kamu.

| Agent | Peran |
|---|---|
| **Blueprint Parser** | Memvalidasi & mem-parse Blueprint terhadap skema resmi. Menolak Blueprint yang tidak valid/lengkap. |
| **Deployment Planner** | Menyusun urutan eksekusi (mis. provision database dulu, baru service). |
| **Execution Pipeline** | Menjalankan langkah-langkah sesuai plan, termasuk build image (CNB), inject secret dari Vault/AWS KMS saat runtime. |
| **Provider Adapter** | Adapter per-provider: Vercel, Railway, Cloudflare, AWS, dan lainnya. Menerjemahkan Blueprint generik menjadi API call spesifik provider. |
| **Health Checker** | Verifikasi bahwa layanan yang di-deploy benar-benar hidup dan sehat (health endpoint, status code, dsb). |
| **Deployment Report** | Merangkum hasil akhir: sukses/gagal, URL live, log ringkas. |
| **Chat Timeline / Status** | Menyalurkan progres real-time ke UI chat user. |

**Batas tanggung jawab:** Deploy Agent tidak pernah menebak keputusan
arsitektur sendiri — ia murni eksekutor dari apa yang sudah diputuskan di
Blueprint. Jika Blueprint ambigu atau tidak lengkap, Deploy Agent
**menolak eksekusi** dan melempar error balik ke Chat Timeline, bukan
mengambil keputusan sendiri.

---

## 4. Kontrak Data: DeployBuddy Blueprint (skema minimum)

```json
{
  "blueprint_id": "string",
  "repo_context": {
    "detected_stack": ["nextjs", "golang"],
    "layers": ["frontend", "backend", "database"],
    "architecture_pattern": "stateless | stateful"
  },
  "user_requirement": {
    "expected_budget": "number",
    "target_ccu": "number",
    "target_region": "string",
    "service_type": ["web_frontend", "backend", "ai_model", "..."]
  },
  "recommendation": {
    "architecture": "serverless | container | kubernetes",
    "primary_provider": "string",
    "region": "string",
    "reasoning": "string"
  },
  "resource_estimation": {
    "cpu": "string",
    "ram": "string",
    "storage": "string",
    "database": "string"
  },
  "cost_estimation": {
    "compute": "number",
    "storage": "number",
    "egress_bandwidth": "number",
    "public_ip": "number",
    "total_monthly_estimate": "number"
  },
  "provider_comparison": [
    { "provider": "string", "price": "number", "maintenance_effort": "low|medium|high", "scalability": "low|medium|high" }
  ],
  "deployment_config_refs": ["Dockerfile", "docker-compose.yml", "github-actions.yml"],
  "risk_notes": ["string"],
  "requires_user_confirmation_for_auto_deploy": true
}
```

**Aturan validasi wajib:**
- `repo_context.detected_stack` tidak boleh kosong — jika kosong, Blueprint
  tidak valid dan tidak boleh diteruskan ke Deploy Agent.
- `recommendation.architecture` harus konsisten dengan `detected_stack`
  (mis. tidak boleh `serverless` murni untuk stack yang memerlukan proses
  long-running/stateful tanpa catatan risiko eksplisit di `risk_notes`).
- `requires_user_confirmation_for_auto_deploy` harus `true` secara default;
  hanya berubah `false` setelah ada konfirmasi eksplisit dari user di chat.

---

## 5. Aturan Interaksi Antar Agent

1. **Urutan searah (tidak melompat):** Repository Analyzer → Context Builder
   → Prompt Composer → LLM Core → output terstruktur. Tidak ada agent yang
   memanggil balik agent sebelumnya dalam satu siklus.
2. **RepoContext bersifat immutable** setelah dihasilkan Repository Analyzer,
   sampai user secara eksplisit memberi kode/repo baru.
3. **Satu LLM call per siklus rekomendasi.** Iterasi berikutnya (mis. user
   mengubah budget) memicu siklus baru dengan `PreviousBlueprint` sebagai
   referensi, bukan memanggil LLM berkali-kali dalam satu siklus yang sama.
4. **Serah terima ke Deploy Agent hanya lewat Blueprint tervalidasi**, tidak
   pernah lewat raw chat response atau asumsi implisit.
5. **Kegagalan di satu agent tidak boleh diam-diam ditutupi** oleh agent
   berikutnya — setiap error diteruskan ke Chat Timeline agar user tahu di
   tahap mana proses berhenti.

---

## 6. Metrik Keberhasilan Sistem (Technical)

- AI Agent dapat mendeteksi stack aplikasi dari repository dengan akurat.
- AI Agent dapat membedakan frontend, backend, database, dan service
  pendukung.
- Sistem dapat membandingkan minimal 5 provider pada tahap MVP.
- Sistem menghasilkan output dalam format yang konsisten (tidak berubah
  struktur antar-request).
- Chatbot dapat menjawab pertanyaan lanjutan berdasarkan konteks user
  (menggunakan `PreviousBlueprint` + histori percakapan).
