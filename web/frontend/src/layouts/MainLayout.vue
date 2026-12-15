<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  DataAnalysis,
  Coin,
  Document,
  Files,
  Management,
  OfficeBuilding,
  EditPen,
  Tickets,
  UserFilled,
  Bell,
} from "@element-plus/icons-vue";

import { businessRoleLabels } from "../api/business";
import { listNotices, markRead, type Notice } from "../api/collaboration";
import { useAuthStore } from "../stores/auth";

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const notices = ref<Notice[]>([]);
const unread = ref(0);
const noticeError = ref(false);
let poll: number | undefined;

async function refreshNotices() {
  if (!auth.isAuthenticated) return;
  try {
    const response = await listNotices();
    notices.value = response.items;
    unread.value = response.unread;
    noticeError.value = false;
  } catch { noticeError.value = true; }
}

async function readNotice(row?: Notice) {
  try { if (!row || !row.read) await markRead(row?.id); }
  catch { noticeError.value = true; }
  if (row) await router.push(row.path);
  await refreshNotices();
}

onMounted(() => { void refreshNotices(); poll = window.setInterval(refreshNotices, 60000); });
onUnmounted(() => window.clearInterval(poll));
watch(() => route.fullPath, refreshNotices);
const anyPermission = (...permissions: string[]) => permissions.some((permission) => auth.hasPermission(permission));
const canManageTeam = computed(() => auth.user?.business_roles?.some((role) => role === 'center' || role === 'team_lead'));

const roleLabel = computed(() => {
  const labels = {
    admin: "系统管理员",
    manager: "管理人员",
    reviewer: "审核人员",
    viewer: "查询人员",
    participant: "调查业务账号",
  } as const;
  const roles = auth.user?.business_roles?.map((role) => businessRoleLabels[role]) ?? [];
  return roles.length ? roles.join(" · ") : auth.user ? labels[auth.user.role] : "";
});

async function logout() {
  await auth.logout();
  await router.replace("/login");
}
</script>

<template>
  <el-container class="app-shell">
    <el-aside width="232px" class="sidebar">
      <div class="brand">
        <div class="brand-mark"><span>引</span></div>
        <div>
          <div class="brand-title">引大调查数据中心</div>
          <div class="brand-subtitle">中心业务管理平台</div>
        </div>
      </div>

      <el-menu
        :default-active="route.path"
        router
        class="side-menu"
        background-color="transparent"
        text-color="#c8d1dc"
        active-text-color="#ffffff"
      >
        <el-menu-item index="/">
          <el-icon><DataAnalysis /></el-icon>
          <span>工作台</span>
        </el-menu-item>
        <el-menu-item-group v-if="canManageTeam || anyPermission('projects.read', 'business.people', 'master_data.read')">
          <template #title><span class="menu-group-title">调查准备</span></template>
          <el-menu-item v-if="auth.hasPermission('projects.read')" index="/projects">
            <el-icon><Management /></el-icon>
            <span>项目管理</span>
          </el-menu-item>
          <el-menu-item v-if="canManageTeam" index="/teams">
            <el-icon><UserFilled /></el-icon><span>专班管理</span>
          </el-menu-item>
          <el-menu-item v-if="auth.hasPermission('business.people')" index="/people">
            <el-icon><UserFilled /></el-icon><span>{{ auth.isAdmin ? "中心权限" : "项目人员" }}</span>
          </el-menu-item>
          <el-menu-item v-if="auth.hasPermission('master_data.read')" index="/master-data">
            <el-icon><OfficeBuilding /></el-icon>
            <span>单位与渠系</span>
          </el-menu-item>
        </el-menu-item-group>
        <el-menu-item-group v-if="anyPermission('tasks.read', 'online_entries.read')">
          <template #title><span class="menu-group-title">调查执行</span></template>
          <el-menu-item v-if="auth.hasPermission('tasks.read')" index="/tasks">
            <el-icon><Document /></el-icon>
            <span>任务管理</span>
          </el-menu-item>
          <el-menu-item v-if="auth.hasPermission('online_entries.read')" index="/online-entry">
            <el-icon><EditPen /></el-icon>
            <span>{{ auth.hasPermission("online_entries.write") ? "在线录入" : "在线记录" }}</span>
          </el-menu-item>
        </el-menu-item-group>
        <el-menu-item-group v-if="anyPermission('online_entries.review', 'results.read', 'central_records.read', 'projects.read')">
          <template #title><span class="menu-group-title">成果管理</span></template>
          <el-menu-item v-if="auth.hasPermission('projects.read')" index="/delivery">
            <el-icon><Files /></el-icon><span>成果交付</span>
          </el-menu-item>
          <el-menu-item v-if="auth.hasPermission('online_entries.review')" index="/online-reviews">
            <el-icon><Tickets /></el-icon>
            <span>在线记录审核</span>
          </el-menu-item>
          <el-menu-item v-if="auth.hasPermission('results.read')" index="/results">
            <el-icon><Files /></el-icon>
            <span>{{ auth.hasPermission("results.review") ? "成果包审核" : "成果包台账" }}</span>
          </el-menu-item>
          <el-menu-item v-if="auth.hasPermission('central_records.read')" index="/engineering-ledger">
            <el-icon><OfficeBuilding /></el-icon><span>工程台账</span>
          </el-menu-item>
          <el-menu-item v-if="auth.hasPermission('central_records.read')" index="/central-records">
            <el-icon><Coin /></el-icon>
            <span>正式成果库</span>
          </el-menu-item>
        </el-menu-item-group>
        <el-menu-item-group v-if="auth.isAdmin || auth.hasPermission('audit.read')">
          <template #title><span class="menu-group-title">系统管理</span></template>
          <el-menu-item v-if="auth.isAdmin" index="/users">
            <el-icon><UserFilled /></el-icon>
            <span>用户与权限</span>
          </el-menu-item>
          <el-menu-item v-if="auth.hasPermission('audit.read')" index="/audit">
            <el-icon><Tickets /></el-icon>
            <span>操作记录</span>
          </el-menu-item>
        </el-menu-item-group>
      </el-menu>
    </el-aside>

    <el-container>
      <el-header class="topbar">
        <div>
          <div class="page-title">引大入秦灌区现状调查数据中心</div>
          <div class="page-subtitle">
            <span class="live-dot"></span>
            中心端 · 与桌面端协同工作
          </div>
        </div>

        <div class="account-actions">
        <el-popover trigger="click" placement="bottom-end" :width="360" @show="refreshNotices">
          <template #reference><el-badge :value="unread" :hidden="!unread" :max="99"><el-button :icon="Bell" circle aria-label="站内消息" /></el-badge></template>
          <div class="notice-heading"><strong>站内消息</strong><el-button link type="primary" :disabled="!unread" @click="readNotice()">全部标为已读</el-button></div>
          <el-alert v-if="noticeError" title="消息暂时无法更新，请稍后刷新" type="warning" :closable="false" />
          <el-empty v-else-if="!notices.length" description="暂无消息" :image-size="56" />
          <div v-else class="notice-list">
            <button v-for="row in notices" :key="row.id" type="button" :class="{ unread: !row.read }" @click="readNotice(row)">
              <span>{{ row.title }}</span><small>{{ new Date(row.created_at).toLocaleString('zh-CN') }}</small>
            </button>
          </div>
        </el-popover>
        <el-dropdown>
          <div class="user-menu">
            <div class="user-avatar">
              {{ auth.user?.display_name?.slice(0, 1) ?? "用" }}
            </div>
            <div class="user-meta">
              <span class="user-name">{{ auth.user?.display_name }}</span>
              <span class="user-role">{{ roleLabel }}</span>
            </div>
          </div>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item disabled>{{ auth.user?.username }}</el-dropdown-item>
              <el-dropdown-item @click="router.push('/profile')">个人中心</el-dropdown-item>
              <el-dropdown-item divided @click="logout">退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        </div>
      </el-header>

      <el-main class="content">
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>

<style scoped>
.account-actions, .notice-heading { display: flex; align-items: center; gap: 16px; }
.notice-heading { justify-content: space-between; padding-bottom: 6px; }
.notice-list { max-height: 360px; overflow: auto; }
.notice-list button { width: 100%; display: grid; gap: 4px; border: 0; border-bottom: 1px solid #e3eaf2; background: #fff; padding: 10px 8px; color: #263a56; text-align: left; cursor: pointer; }
.notice-list button.unread { border-left: 3px solid #156bc2; background: #f1f7ff; font-weight: 600; }
.notice-list button:hover { background: #e8f3ff; }
.notice-list small { color: #506380; font-weight: 400; }
</style>
