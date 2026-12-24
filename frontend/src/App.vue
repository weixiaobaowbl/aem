<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import {
  DataAnalysis,
  FolderOpened,
  Lock,
  Monitor,
  Setting,
} from '@element-plus/icons-vue'
import { fetchHealth, type HealthStatus } from '@/api/client'
import { useProjectStore } from '@/stores/project'

const route = useRoute()
const projectStore = useProjectStore()
const health = ref<HealthStatus | null>(null)

onMounted(async () => {
  try {
    health.value = await fetchHealth()
    await projectStore.loadProjects()
  } catch {
    health.value = { status: 'offline', mysql: 'error', redis: 'error' }
  }
})
</script>

<template>
  <el-container class="aem-shell">
    <el-aside width="220px" class="aem-aside">
      <div class="aem-logo">
        <span class="aem-logo-badge">AEM</span>
        <span>Agent 评测中台</span>
      </div>
      <el-menu
        :default-active="route.path"
        router
        background-color="#0f172a"
        text-color="#cbd5e1"
        active-text-color="#38bdf8"
        class="aem-menu"
      >
        <el-menu-item index="/evaluations">
          <el-icon><DataAnalysis /></el-icon>
          <span>评测中心与报告</span>
        </el-menu-item>
        <el-menu-item index="/datasets">
          <el-icon><FolderOpened /></el-icon>
          <span>数据集与沙箱用例</span>
        </el-menu-item>
        <el-menu-item index="/gates">
          <el-icon><Lock /></el-icon>
          <span>质量门禁与 CI</span>
        </el-menu-item>
        <el-menu-item index="/monitor">
          <el-icon><Monitor /></el-icon>
          <span>线上监控与 Badcase</span>
        </el-menu-item>
        <el-menu-item index="/settings">
          <el-icon><Setting /></el-icon>
          <span>模型池与裁判校准</span>
        </el-menu-item>
      </el-menu>
    </el-aside>

    <el-container>
      <el-header class="aem-header">
        <div class="header-left">
          <el-select
            v-model="projectStore.currentProjectId"
            placeholder="选择被测 Agent 项目"
            style="width: 260px"
          >
            <el-option
              v-for="item in projectStore.projects"
              :key="item.id"
              :label="`${item.name} (${item.code})`"
              :value="item.id"
            />
          </el-select>
        </div>
        <div class="header-right">
          <el-tag
            v-if="health"
            :type="health.status === 'healthy' ? 'success' : 'danger'"
            effect="light"
          >
            API: {{ health.status }} · MySQL: {{ health.mysql }} · Redis: {{ health.redis }}
          </el-tag>
        </div>
      </el-header>

      <el-main class="aem-main">
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>

<style>
html,
body,
#app {
  margin: 0;
  height: 100%;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
}

.aem-shell {
  height: 100vh;
}

.aem-aside {
  background-color: #0f172a;
  color: #f8fafc;
  display: flex;
  flex-direction: column;
}

.aem-logo {
  height: 60px;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 20px;
  font-size: 16px;
  font-weight: 600;
  border-bottom: 1px solid #1e293b;
}

.aem-logo-badge {
  background: #0284c7;
  color: #fff;
  padding: 2px 8px;
  border-radius: 6px;
  font-size: 13px;
}

.aem-menu {
  border-right: none;
  flex: 1;
}

.aem-header {
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
}

.aem-main {
  background: #f8fafc;
  padding: 20px;
}
</style>
