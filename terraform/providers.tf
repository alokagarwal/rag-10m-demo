locals {
  k8s_host = kind_cluster.rag.endpoint
  k8s_cert = kind_cluster.rag.client_certificate
  k8s_key  = kind_cluster.rag.client_key
  k8s_ca   = kind_cluster.rag.cluster_ca_certificate
}

provider "kubernetes" {
  host                   = local.k8s_host
  client_certificate     = local.k8s_cert
  client_key             = local.k8s_key
  cluster_ca_certificate = local.k8s_ca
}

provider "helm" {
  kubernetes {
    host                   = local.k8s_host
    client_certificate     = local.k8s_cert
    client_key             = local.k8s_key
    cluster_ca_certificate = local.k8s_ca
  }
}

provider "kubectl" {
  host                   = local.k8s_host
  client_certificate     = local.k8s_cert
  client_key             = local.k8s_key
  cluster_ca_certificate = local.k8s_ca
  load_config_file       = false
}