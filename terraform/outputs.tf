output "opensearch_url" {
  value = "http://localhost:9200"
}

output "redis_url" {
  value = "redis://localhost:6379/0"
}

output "watch_workers" {
  value = "kubectl --kubeconfig terraform/kubeconfig get pods -l app=rag-worker -w"
}
output "query_api" {
  value = "make api, then open http://localhost:8000"
}
