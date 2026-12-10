locals {
  repo_dir = abspath("${path.module}/..")
  # Rebuild the worker image only when a file it actually runs changes
  worker_files = ["worker.py", "chunking.py", "cache.py", "config.py"]
  app_hash = sha256(join("", concat(
    [for f in local.worker_files : filesha256("${local.repo_dir}/app/${f}")],
    [filesha256("${local.repo_dir}/Dockerfile")],
  )))
}

# ---------- Redis: queue and caches ----------

resource "kubernetes_deployment_v1" "redis" {
  metadata {
    name      = "redis"
    namespace = "default"
  }
  spec {
    replicas = 1
    selector {
      match_labels = { app = "redis" }
    }
    template {
      metadata {
        labels = { app = "redis" }
      }
      spec {
        container {
          name  = "redis"
          image = "redis:7-alpine"
          port {
            container_port = 6379
          }
        }
      }
    }
  }
}

resource "kubernetes_service_v1" "redis" {
  metadata {
    name      = "redis"
    namespace = "default"
  }
  spec {
    type     = "NodePort"
    selector = { app = "redis" }
    port {
      port        = 6379
      target_port = 6379
      node_port   = 30379
    }
  }
}

# ---------- Worker image: build and load into kind ----------

resource "null_resource" "worker_image" {
  triggers = {
    app_hash = local.app_hash
    cluster  = kind_cluster.rag.id
  }

  provisioner "local-exec" {
    working_dir = local.repo_dir
    # Import straight into each node's containerd rather than `kind load`, which fails with
    # "failed to detect containerd snapshotter" when the kind CLI is older than the node image
    command     = <<-EOT
      set -e
      docker build --target worker -t ${var.worker_image} .
      # pods only run on the worker node (control-plane is tainted), so skip it
      for node in $(kind get nodes --name ${var.cluster_name} | grep -v control-plane); do
        echo "loading ${var.worker_image} into $node"
        docker save ${var.worker_image} | docker exec -i "$node" ctr --namespace=k8s.io images import -
      done
    EOT
  }
}

# ---------- Ingestion workers ----------

resource "kubernetes_deployment_v1" "worker" {
  metadata {
    name      = "rag-worker"
    namespace = "default"
  }

  spec {
    replicas = 0   # KEDA scales this
    selector {
      match_labels = { app = "rag-worker" }
    }
    template {
      metadata {
        labels      = { app = "rag-worker" }
        annotations = { "rag-demo/app-hash" = local.app_hash }
      }
      spec {
        termination_grace_period_seconds = 30
        container {
          name              = "worker"
          image             = var.worker_image
          image_pull_policy = "IfNotPresent"

          env {
            name  = "OPENSEARCH_URL"
            value = "http://opensearch-cluster-master:9200"
          }
          env {
            name  = "REDIS_URL"
            value = "redis://redis:6379/0"
          }

          resources {
            requests = {
              cpu    = "250m"
              memory = "768Mi"
            }
            limits = {
              memory = "1536Mi"
            }
          }
        }
      }
    }
  }

  wait_for_rollout = false

  lifecycle {
    ignore_changes = [spec[0].replicas]
  }

  depends_on = [
    null_resource.worker_image,
    helm_release.opensearch,
    kubernetes_service_v1.redis,
  ]
}

# ---------- KEDA: scale workers on queue length ----------

resource "kubectl_manifest" "worker_scaler" {
  yaml_body = yamlencode({
    apiVersion = "keda.sh/v1alpha1"
    kind       = "ScaledObject"
    metadata = {
      name      = "rag-worker"
      namespace = "default"
    }
    spec = {
      scaleTargetRef  = { name = kubernetes_deployment_v1.worker.metadata[0].name }
      minReplicaCount = 0
      maxReplicaCount = var.max_workers
      pollingInterval = 5
      cooldownPeriod  = 60
      triggers = [{
        type = "redis"
        metadata = {
          address    = "redis.default.svc.cluster.local:6379"
          listName   = "ingest:queue"
          listLength = tostring(var.docs_per_worker)
        }
      }]
    }
  })

  depends_on = [helm_release.keda, kubernetes_deployment_v1.worker]
}