variable "cluster_name" {
  type    = string
  default = "rag"
}

variable "worker_image" {
  type    = string
  default = "rag-worker:dev"   # not "latest", so kind uses the loaded image
}

variable "max_workers" {
  type    = number
  default = 4
}

variable "docs_per_worker" {
  type        = number
  default     = 10
  description = "KEDA adds one worker per this many queued documents"
}
variable "api_image" {
  type    = string
  default = "rag-api:dev"
}

variable "ollama_url" {
  type        = string
  default     = "http://host.docker.internal:11434"
  description = "Ollama on the Mac, as seen from inside the kind cluster (Docker Desktop's host alias)"
}
