# ---------- Query API: the RAG query path as a FastAPI service ----------
# Models load once when the pod starts. Ollama stays on the Mac (Docker Desktop's
# host.docker.internal reaches it); in production this would be Bedrock or a GPU service.

locals {
  # Rebuild the API image only when a file it actually runs changes
  api_files = ["api.py", "query.py", "cache.py", "citations.py", "config.py"]
  api_hash = sha256(join("", concat(
    [for f in local.api_files : filesha256("${local.repo_dir}/app/${f}")],
    [filesha256("${local.repo_dir}/Dockerfile")],
  )))
}

resource "null_resource" "api_image" {
  triggers = {
    api_hash = local.api_hash
    cluster  = kind_cluster.rag.id
  }

  provisioner "local-exec" {
    working_dir = local.repo_dir
    command     = <<-EOT
      set -e
      docker build --target api -t ${var.api_image} .
      # pods only run on the worker node (control-plane is tainted), so skip it
      for node in $(kind get nodes --name ${var.cluster_name} | grep -v control-plane); do
        echo "loading ${var.api_image} into $node"
        docker save ${var.api_image} | docker exec -i "$node" ctr --namespace=k8s.io images import -
      done
    EOT
  }
}

resource "kubernetes_deployment_v1" "api" {
  metadata {
    name      = "rag-api"
    namespace = "default"
  }

  spec {
    replicas = 1
    selector {
      match_labels = { app = "rag-api" }
    }
    template {
      metadata {
        labels      = { app = "rag-api" }
        annotations = { "rag-demo/api-hash" = local.api_hash }
      }
      spec {
        container {
          name              = "api"
          image             = var.api_image
          image_pull_policy = "IfNotPresent"

          port {
            container_port = 8000
          }

          env {
            name  = "OPENSEARCH_URL"
            value = "http://opensearch-cluster-master:9200"
          }
          env {
            name  = "REDIS_URL"
            value = "redis://redis:6379/0"
          }
          env {
            name  = "OLLAMA_URL"
            value = var.ollama_url
          }

          # Up to ~5 min to load both models on a laptop CPU before traffic is sent
          startup_probe {
            http_get {
              path = "/healthz"
              port = 8000
            }
            period_seconds    = 10
            failure_threshold = 30
          }
          readiness_probe {
            http_get {
              path = "/healthz"
              port = 8000
            }
            period_seconds = 10
          }

          resources {
            requests = {
              cpu    = "500m"
              memory = "1536Mi"
            }
            limits = {
              memory = "3Gi"
            }
          }
        }
      }
    }
  }

  wait_for_rollout = false

  depends_on = [
    null_resource.api_image,
    helm_release.opensearch,
    kubernetes_service_v1.redis,
  ]
}

resource "kubernetes_service_v1" "api" {
  metadata {
    name      = "rag-api"
    namespace = "default"
  }
  spec {
    selector = { app = "rag-api" }
    port {
      port        = 8000
      target_port = 8000
    }
  }
}
