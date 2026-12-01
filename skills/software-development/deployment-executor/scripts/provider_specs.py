"""
Deployment Executor — Provider reference data.

Each entry describes how to deploy to a specific provider:
  - auth env var name
  - default deploy method
  - 3 methods: REST API request / CLI command / Python SDK
  - preflight checks
  - health check pattern
  - rollback command
  - estimated duration

Reference: provider official docs (fetched 2026-07-07). MVP uses
hard-coded data; future versions parse OpenAPI specs (PRD P3.a).

Note: Auth env vars are NAMES ONLY. The skill never holds or
transmits actual token values. The Deploy Agent fetches them from
Vault/KMS at runtime (PRD P4.f).
"""

PROVIDER_SPECS = {
    "Vercel": {
        "slug": "vercel",
        "auth": {
            "type": "bearer_token",
            "env_var": "VERCEL_TOKEN",
            "how_to_get": "https://vercel.com/account/tokens",
        },
        "deploy_method": "rest_api",
        "request": {
            "method": "POST",
            "url": "https://api.vercel.com/v13/deployments",
            "headers": {
                "Authorization": "Bearer ${VERCEL_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {
                "name": "${PROJECT_NAME}",
                "target": "production",
                "gitSource": {"type": "github", "repo": "${GITHUB_REPO}"},
                "env": [],
            },
        },
        "cli": {
            "command": "vercel --prod --yes --token ${VERCEL_TOKEN}",
            "preflight": "vercel login --token ${VERCEL_TOKEN}",
            "postflight": "vercel ls",
        },
        "python_sdk": {
            "pip_install": "vercel-py",
            "code": "import vercel\nvercel.deploy(project='${PROJECT_NAME}', token=os.environ['VERCEL_TOKEN'])",
        },
        "preflight_checks": [
            "vercel.json or package.json present",
            "VERCEL_TOKEN env var set",
            "git repo connected to Vercel",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${PROJECT_NAME}.vercel.app/api/health",
            "expected_status": 200,
            "timeout_seconds": 30,
        },
        "rollback": {
            "command": "vercel rollback ${DEPLOYMENT_ID}",
        },
        "estimated_duration_seconds": 90,
    },

    "Railway": {
        "slug": "railway",
        "auth": {
            "type": "bearer_token",
            "env_var": "RAILWAY_TOKEN",
            "how_to_get": "https://railway.app/account/tokens",
        },
        "deploy_method": "cli",
        "request": {
            "method": "POST",
            "url": "https://backboard.railway.com/graphql/v2",
            "headers": {
                "Authorization": "Bearer ${RAILWAY_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {
                "query": "mutation { deploymentCreate(input: { serviceId: \"${SERVICE_ID}\" }) { id } }",
            },
        },
        "cli": {
            "command": "railway up --service ${SERVICE_ID} --token ${RAILWAY_TOKEN}",
            "preflight": "railway login --token ${RAILWAY_TOKEN}",
            "postflight": "railway status",
        },
        "python_sdk": {
            "pip_install": "railway",
            "code": "from railway import Railway\nrailway = Railway(token=os.environ['RAILWAY_TOKEN'])\nrailway.deploy(service_id=os.environ['SERVICE_ID'])",
        },
        "preflight_checks": [
            "railway.toml or Dockerfile present",
            "RAILWAY_TOKEN env var set",
            "SERVICE_ID env var set",
            "Project linked to GitHub repo",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${SERVICE_NAME}.up.railway.app/health",
            "expected_status": 200,
            "timeout_seconds": 30,
        },
        "rollback": {
            "command": "railway rollback",
        },
        "estimated_duration_seconds": 120,
    },

    "Render": {
        "slug": "render",
        "auth": {
            "type": "bearer_token",
            "env_var": "RENDER_API_KEY",
            "how_to_get": "https://dashboard.render.com/u/api_keys",
        },
        "deploy_method": "rest_api",
        "request": {
            "method": "POST",
            "url": "https://api.render.com/v1/services/${SERVICE_ID}/deploys",
            "headers": {
                "Authorization": "Bearer ${RENDER_API_KEY}",
                "Content-Type": "application/json",
            },
            "body_template": {"clearCache": "do_not_clear"},
        },
        "cli": {
            "command": "render deploy --service ${SERVICE_ID} --api-key ${RENDER_API_KEY}",
        },
        "python_sdk": {
            "pip_install": "render-sdk",
            "code": "import render\nrender.deploy(service_id=os.environ['SERVICE_ID'], token=os.environ['RENDER_API_KEY'])",
        },
        "preflight_checks": [
            "render.yaml or Dockerfile present",
            "RENDER_API_KEY env var set",
            "SERVICE_ID env var set",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${SERVICE_NAME}.onrender.com/healthz",
            "expected_status": 200,
            "timeout_seconds": 30,
        },
        "rollback": {
            "command": "render rollback --service ${SERVICE_ID} --deploy ${DEPLOY_ID}",
        },
        "estimated_duration_seconds": 180,
    },

    "Fly.io": {
        "slug": "fly",
        "auth": {
            "type": "bearer_token",
            "env_var": "FLY_API_TOKEN",
            "how_to_get": "fly auth token (after `fly auth login`)",
        },
        "deploy_method": "cli",
        "request": {
            "method": "POST",
            "url": "https://api.fly.io/v1/apps/${APP_NAME}/deploys",
            "headers": {
                "Authorization": "Bearer ${FLY_API_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {"strategy": "rolling"},
        },
        "cli": {
            "command": "flyctl deploy --app ${APP_NAME} --region ${REGION} --dockerfile Dockerfile --access-token ${FLY_API_TOKEN}",
            "preflight": "fly auth login",
            "postflight": "fly status --app ${APP_NAME}",
        },
        "python_sdk": {
            "pip_install": "fly-machines",
            "code": "# Fly.io has limited official Python SDK; recommend CLI",
        },
        "preflight_checks": [
            "fly.toml present",
            "Dockerfile present",
            "FLY_API_TOKEN env var set",
            "APP_NAME env var set",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${APP_NAME}.fly.dev/health",
            "expected_status": 200,
            "timeout_seconds": 30,
        },
        "rollback": {
            "command": "fly releases rollback --app ${APP_NAME}",
        },
        "estimated_duration_seconds": 90,
    },

    "Cloudflare Pages+Workers": {
        "slug": "cloudflare",
        "auth": {
            "type": "bearer_token",
            "env_var": "CLOUDFLARE_API_TOKEN",
            "how_to_get": "https://dash.cloudflare.com/profile/api-tokens",
        },
        "deploy_method": "cli",
        "request": {
            "method": "POST",
            "url": "https://api.cloudflare.com/client/v4/accounts/${ACCOUNT_ID}/pages/projects/${PROJECT_NAME}/deployments",
            "headers": {
                "Authorization": "Bearer ${CLOUDFLARE_API_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {},
        },
        "cli": {
            "command": "wrangler pages deploy ./dist --project-name ${PROJECT_NAME}",
            "preflight": "wrangler login",
            "postflight": "wrangler pages deployment list --project-name ${PROJECT_NAME}",
        },
        "python_sdk": {
            "pip_install": "cloudflare",
            "code": "import cloudflare\ncf = cloudflare.Client(token=os.environ['CLOUDFLARE_API_TOKEN'])\ncf.pages.deploy(project='${PROJECT_NAME}')",
        },
        "preflight_checks": [
            "wrangler.toml or pages config present",
            "CLOUDFLARE_API_TOKEN env var set",
            "ACCOUNT_ID env var set",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${PROJECT_NAME}.pages.dev",
            "expected_status": 200,
            "timeout_seconds": 15,
        },
        "rollback": {
            "command": "wrangler pages deployment rollback --project-name ${PROJECT_NAME} --deployment-id ${DEPLOY_ID}",
        },
        "estimated_duration_seconds": 60,
    },

    "AWS ECS Fargate": {
        "slug": "aws-ecs",
        "auth": {
            "type": "aws_credentials",
            "env_var": "AWS_ACCESS_KEY_ID + AWS_SECRET_ACCESS_KEY",
            "how_to_get": "IAM console → Users → Security credentials",
        },
        "deploy_method": "cli",
        "request": {
            "method": "POST",
            "url": "https://ecs.${AWS_REGION}.amazonaws.com/",
            "headers": {
                "X-Amz-Target": "AmazonEC2ContainerServiceV20141113.UpdateService",
                "Content-Type": "application/x-amz-json-1.1",
                "Authorization": "AWS4-HMAC-SHA256 ...",
            },
            "body_template": {
                "service": "${SERVICE_NAME}",
                "cluster": "${CLUSTER_NAME}",
                "forceNewDeployment": True,
            },
        },
        "cli": {
            "command": "aws ecs update-service --cluster ${CLUSTER_NAME} --service ${SERVICE_NAME} --force-new-deployment --region ${AWS_REGION}",
            "preflight": "aws sts get-caller-identity",
            "postflight": "aws ecs describe-services --cluster ${CLUSTER_NAME} --services ${SERVICE_NAME}",
        },
        "python_sdk": {
            "pip_install": "boto3",
            "code": "import boto3\nclient = boto3.client('ecs')\nclient.update_service(cluster=..., service=..., force_new_deployment=True)",
        },
        "preflight_checks": [
            "Dockerfile present",
            "ECR repository exists",
            "ECS cluster + service defined",
            "AWS credentials configured",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${ALB_DNS}/health",
            "expected_status": 200,
            "timeout_seconds": 60,
        },
        "rollback": {
            "command": "aws ecs update-service --cluster ${CLUSTER_NAME} --service ${SERVICE_NAME} --task-definition ${PREVIOUS_TASK_DEF}",
        },
        "estimated_duration_seconds": 300,
    },

    "GCP Cloud Run": {
        "slug": "gcp-cloudrun",
        "auth": {
            "type": "service_account",
            "env_var": "GOOGLE_APPLICATION_CREDENTIALS (path to JSON file)",
            "how_to_get": "GCP Console → IAM → Service Accounts → Create Key",
        },
        "deploy_method": "cli",
        "request": {
            "method": "POST",
            "url": "https://run.googleapis.com/v2/projects/${PROJECT_ID}/locations/${REGION}/services/${SERVICE_NAME}",
            "headers": {
                "Authorization": "Bearer ${GCP_ACCESS_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {},
        },
        "cli": {
            "command": "gcloud run deploy ${SERVICE_NAME} --image gcr.io/${PROJECT_ID}/${SERVICE_NAME} --region ${REGION} --platform managed",
            "preflight": "gcloud auth activate-service-account --key-file ${GOOGLE_APPLICATION_CREDENTIALS}",
            "postflight": "gcloud run services describe ${SERVICE_NAME} --region ${REGION}",
        },
        "python_sdk": {
            "pip_install": "google-cloud-run",
            "code": "from google.cloud import run_v2\nclient = run_v2.ServicesClient()\nclient.update_service(name=...)",
        },
        "preflight_checks": [
            "Dockerfile present",
            "Image pushed to GCR or Artifact Registry",
            "Service account has Cloud Run Admin role",
            "GCP_PROJECT_ID env var set",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${SERVICE_NAME}-${HASH}-${REGION}.a.run.app/health",
            "expected_status": 200,
            "timeout_seconds": 30,
        },
        "rollback": {
            "command": "gcloud run services update-traffic ${SERVICE_NAME} --to-revisions=${PREVIOUS_REVISION}=100",
        },
        "estimated_duration_seconds": 180,
    },

    "DO App Platform": {
        "slug": "do-app",
        "auth": {
            "type": "bearer_token",
            "env_var": "DIGITALOCEAN_TOKEN",
            "how_to_get": "https://cloud.digitalocean.com/account/api/tokens",
        },
        "deploy_method": "rest_api",
        "request": {
            "method": "POST",
            "url": "https://api.digitalocean.com/v2/apps/${APP_ID}/deployments",
            "headers": {
                "Authorization": "Bearer ${DIGITALOCEAN_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {"force_build": True},
        },
        "cli": {
            "command": "doctl apps create-deployment ${APP_ID}",
            "preflight": "doctl auth init --access-token ${DIGITALOCEAN_TOKEN}",
        },
        "python_sdk": {
            "pip_install": "pydo",
            "code": "import pydo\nclient = pydo.Client(token=os.environ['DIGITALOCEAN_TOKEN'])\nclient.apps.create_deployment(app_id=...)",
        },
        "preflight_checks": [
            "app.yaml or Dockerfile present",
            "DIGITALOCEAN_TOKEN env var set",
            "APP_ID env var set",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${APP_NAME}-${HASH}.ondigitalocean.app/health",
            "expected_status": 200,
            "timeout_seconds": 30,
        },
        "rollback": {
            "command": "doctl apps rollback ${APP_ID} --deployment-id ${DEPLOY_ID}",
        },
        "estimated_duration_seconds": 180,
    },

    "Hetzner Cloud": {
        "slug": "hetzner",
        "auth": {
            "type": "bearer_token",
            "env_var": "HCLOUD_TOKEN",
            "how_to_get": "Hetzner Cloud Console → Security → API Tokens",
        },
        "deploy_method": "cli",
        "request": {
            "method": "POST",
            "url": "https://api.hetzner.cloud/v1/servers",
            "headers": {
                "Authorization": "Bearer ${HCLOUD_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {
                "name": "${SERVER_NAME}",
                "server_type": "cx21",
                "image": "ubuntu-22.04",
                "cloud_init": "${CLOUD_INIT_YAML}",
            },
        },
        "cli": {
            "command": "hcloud server create --name ${SERVER_NAME} --type cx21 --image ubuntu-22.04 --cloud-init-from-file cloud-init.yaml",
            "preflight": "hcloud context create hetzner",
            "postflight": "hcloud server list",
        },
        "python_sdk": {
            "pip_install": "hcloud-python",
            "code": "from hcloud import Client\nclient = Client(token=os.environ['HCLOUD_TOKEN'])\nclient.servers.create(name=..., server_type=..., image=...)",
        },
        "preflight_checks": [
            "cloud-init.yaml or Dockerfile present",
            "HCLOUD_TOKEN env var set",
            "SSH key uploaded to Hetzner",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "http://${SERVER_IP}/health",
            "expected_status": 200,
            "timeout_seconds": 30,
        },
        "rollback": {
            "command": "hcloud server delete ${OLD_SERVER_NAME} (after new server verified)",
        },
        "estimated_duration_seconds": 240,
    },

    "Azure Container Apps": {
        "slug": "azure",
        "auth": {
            "type": "service_principal",
            "env_var": "AZURE_CREDENTIALS (JSON with tenantId, clientId, clientSecret)",
            "how_to_get": "Azure Portal → App registrations → Certificates & secrets",
        },
        "deploy_method": "cli",
        "request": {
            "method": "POST",
            "url": "https://management.azure.com/subscriptions/${SUBSCRIPTION_ID}/resourceGroups/${RESOURCE_GROUP}/providers/Microsoft.App/containerApps/${APP_NAME}",
            "headers": {
                "Authorization": "Bearer ${AZURE_ACCESS_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {},
        },
        "cli": {
            "command": "az containerapp up --name ${APP_NAME} --resource-group ${RESOURCE_GROUP} --image ${IMAGE} --environment ${ENV_NAME}",
            "preflight": "az login --service-principal -u ${CLIENT_ID} -p ${CLIENT_SECRET} --tenant ${TENANT_ID}",
            "postflight": "az containerapp show --name ${APP_NAME} --resource-group ${RESOURCE_GROUP}",
        },
        "python_sdk": {
            "pip_install": "azure-mgmt-appcontainers",
            "code": "from azure.mgmt.appcontainers import ContainerAppsAPIClient\nfrom azure.identity import DefaultAzureCredential\nclient = ContainerAppsAPIClient(credential=DefaultAzureCredential(), subscription_id=...)",
        },
        "preflight_checks": [
            "Dockerfile present",
            "Image pushed to ACR",
            "Service principal has Container Apps Contributor role",
            "AZURE_CREDENTIALS env var set",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${APP_NAME}.${HASH}.eastus.azurecontainerapps.io/health",
            "expected_status": 200,
            "timeout_seconds": 30,
        },
        "rollback": {
            "command": "az containerapp revision list --name ${APP_NAME} --resource-group ${RESOURCE_GROUP}; az containerapp revision activate ...",
        },
        "estimated_duration_seconds": 240,
    },

    "Netlify": {
        "slug": "netlify",
        "auth": {
            "type": "bearer_token",
            "env_var": "NETLIFY_TOKEN",
            "how_to_get": "https://app.netlify.com/user/applications#personal-access-tokens",
        },
        "deploy_method": "rest_api",
        "request": {
            "method": "POST",
            "url": "https://api.netlify.com/api/v1/sites",
            "headers": {
                "Authorization": "Bearer ${NETLIFY_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {
                "name": "${PROJECT_NAME}",
                "repo": {"provider": "github", "repo": "${GITHUB_REPO}"},
            },
        },
        "cli": {
            "command": "netlify deploy --prod --auth=${NETLIFY_TOKEN}",
            "preflight": "netlify login",
        },
        "python_sdk": {
            "pip_install": "netlify-py",
            "code": "import netlify\nnetlify.deploy(site='${PROJECT_NAME}', token=os.environ['NETLIFY_TOKEN'])",
        },
        "preflight_checks": [
            "netlify.toml or package.json present",
            "NETLIFY_TOKEN env var set",
            "ACCOUNT_ID env var set",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${PROJECT_NAME}.netlify.app",
            "expected_status": 200,
            "timeout_seconds": 15,
        },
        "rollback": {
            "command": "netlify rollback",
        },
        "estimated_duration_seconds": 60,
    },

    "Neon": {
        "slug": "neon",
        "auth": {
            "type": "bearer_token",
            "env_var": "NEON_API_KEY",
            "how_to_get": "https://console.neon.tech/app/settings/api-keys",
        },
        "deploy_method": "rest_api",
        "request": {
            "method": "POST",
            "url": "https://console.neon.tech/api/v2/projects",
            "headers": {
                "Authorization": "Bearer ${NEON_API_KEY}",
                "Content-Type": "application/json",
            },
            "body_template": {
                "project": {
                    "name": "${PROJECT_NAME}",
                    "region_id": "aws-ap-southeast-1",
                    "pg_version": 16,
                },
            },
        },
        "cli": {
            "command": "neonctl projects create --name ${PROJECT_NAME}",
            "preflight": "neonctl auth",
        },
        "python_sdk": {
            "pip_install": "neon-api",
            "code": "import neon\nneon.create_project(name='${PROJECT_NAME}')",
        },
        "preflight_checks": [
            "NEON_API_KEY env var set",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://console.neon.tech/api/v2/projects/${PROJECT_ID}",
            "expected_status": 200,
            "timeout_seconds": 10,
        },
        "rollback": {
            "command": "neonctl branches restore",
        },
        "estimated_duration_seconds": 30,
    },

    "Supabase": {
        "slug": "supabase",
        "auth": {
            "type": "personal_access_token",
            "env_var": "SUPABASE_ACCESS_TOKEN",
            "how_to_get": "https://supabase.com/dashboard/account/tokens",
        },
        "deploy_method": "rest_api",
        "request": {
            "method": "POST",
            "url": "https://api.supabase.com/v1/projects",
            "headers": {
                "Authorization": "Bearer ${SUPABASE_ACCESS_TOKEN}",
                "Content-Type": "application/json",
            },
            "body_template": {
                "name": "${PROJECT_NAME}",
                "organization_id": "${ORG_ID}",
                "region": "us-east-1",
                "db_pass": "${DB_PASSWORD}",
            },
        },
        "cli": {
            "command": "supabase projects create ${PROJECT_NAME}",
        },
        "python_sdk": {
            "pip_install": "supabase",
            "code": "from supabase import create_client\nsupabase = create_client('https://api.supabase.com', os.environ['SUPABASE_ACCESS_TOKEN'])",
        },
        "preflight_checks": [
            "SUPABASE_ACCESS_TOKEN env var set",
            "ORG_ID env var set",
            "DB_PASSWORD env var set",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://${PROJECT_NAME}.supabase.co/rest/v1/",
            "expected_status": 200,
            "timeout_seconds": 15,
        },
        "rollback": {
            "command": "supabase projects delete (no native rollback)",
        },
        "estimated_duration_seconds": 60,
    },

    "Modal": {
        "slug": "modal",
        "auth": {
            "type": "token_pair",
            "env_var": "MODAL_TOKEN_ID + MODAL_TOKEN_SECRET",
            "how_to_get": "https://modal.com/settings/tokens",
        },
        "deploy_method": "cli",
        "request": {
            "method": "POST",
            "url": "https://api.modal.com/v1/deploy",
            "headers": {
                "Authorization": "Bearer ${MODAL_TOKEN_ID}:${MODAL_TOKEN_SECRET}",
                "Content-Type": "application/json",
            },
            "body_template": {
                "app_name": "${PROJECT_NAME}",
                "entrypoint": "app.py",
            },
        },
        "cli": {
            "command": "modal deploy --name ${PROJECT_NAME} app.py",
            "preflight": "modal token set --token-id ${MODAL_TOKEN_ID} --token-secret ${MODAL_TOKEN_SECRET}",
            "postflight": "modal app list",
        },
        "python_sdk": {
            "pip_install": "modal",
            "code": "import modal\napp = modal.App('${PROJECT_NAME}')",
        },
        "preflight_checks": [
            "MODAL_TOKEN_ID + MODAL_TOKEN_SECRET env vars set",
            "Python repo with modal app",
            "modal CLI installed in runner",
        ],
        "health_check": {
            "method": "GET",
            "url_pattern": "https://modal.com/apps/${PROJECT_NAME}",
            "expected_status": 200,
            "timeout_seconds": 15,
        },
        "rollback": {
            "command": "modal app rollback ${PREVIOUS_DEPLOYMENT_ID}",
        },
        "estimated_duration_seconds": 120,
    },

}


def get_provider_spec(provider_name: str) -> dict:
    """Look up provider spec by display name. Returns None if not found."""
    return PROVIDER_SPECS.get(provider_name)


def list_providers() -> list[str]:
    """List all known provider names."""
    return list(PROVIDER_SPECS.keys())
