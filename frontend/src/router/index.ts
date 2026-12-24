import { createRouter, createWebHistory } from 'vue-router'
import EvaluationsView from '@/views/EvaluationsView.vue'
import DatasetsView from '@/views/DatasetsView.vue'
import GatesView from '@/views/GatesView.vue'
import MonitorView from '@/views/MonitorView.vue'
import SettingsView from '@/views/SettingsView.vue'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/evaluations' },
    { path: '/evaluations', name: 'evaluations', component: EvaluationsView },
    { path: '/datasets', name: 'datasets', component: DatasetsView },
    { path: '/gates', name: 'gates', component: GatesView },
    { path: '/monitor', name: 'monitor', component: MonitorView },
    { path: '/settings', name: 'settings', component: SettingsView },
  ],
})
