resource "kind_cluster" "rag" {
  name            = var.cluster_name
  wait_for_ready  = true
  kubeconfig_path = abspath("${path.module}/kubeconfig")   # its own file: your ~/.kube/config is untouched

  kind_config {
    kind        = "Cluster"
    api_version = "kind.x-k8s.io/v1alpha4"

    node {
      role = "control-plane"

      extra_port_mappings {
        container_port = 30920   # OpenSearch NodePort
        host_port      = 9200
      }
      extra_port_mappings {
        container_port = 30379   # Redis NodePort
        host_port      = 6379
      }
    }

    node {
      role = "worker"
    }
  }
}