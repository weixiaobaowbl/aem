import { defineStore } from 'pinia'
import { ref } from 'vue'
import { fetchProjects, type AgentProject } from '@/api/client'

export const useProjectStore = defineStore('project', () => {
  const projects = ref<AgentProject[]>([])
  const currentProjectId = ref<number | null>(null)
  const loading = ref(false)

  async function loadProjects() {
    loading.value = true
    try {
      projects.value = await fetchProjects()
      if (currentProjectId.value === null && projects.value.length > 0) {
        currentProjectId.value = projects.value[0].id
      }
    } finally {
      loading.value = false
    }
  }

  return { projects, currentProjectId, loading, loadProjects }
})
