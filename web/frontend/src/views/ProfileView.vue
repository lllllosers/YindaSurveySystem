<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";

import { changePassword, listDepartments, saveMyProfile, standingDutyLabels, type Department, type PersonProfile } from "../api/auth";
import { businessRoleLabels } from "../api/business";
import PersonFields from "../components/PersonFields.vue";
import { useAuthStore } from "../stores/auth";

const auth = useAuthStore();
const router = useRouter();
const departments = ref<Department[]>([]);
const edits = reactive<PersonProfile>({ gender: auth.user?.gender, phone: auth.user?.phone });
const passwords = reactive({ current: "", next: "", repeat: "" });
const saving = ref(false);
const changing = ref(false);
const departmentName = computed(() => departments.value.find((row) => row.uid === (auth.user?.department_uid || auth.user?.office_scope_uid))?.name ?? "待补全");
const duty = computed(() => auth.user?.standing_duty ? standingDutyLabels[auth.user.standing_duty] : "未核定");

onMounted(async () => { try { departments.value = await listDepartments(); } catch { ElMessage.error("所属部门加载失败"); } });

async function save() {
  saving.value = true;
  try {
    auth.user = await saveMyProfile({ gender: edits.gender || null, phone: edits.phone?.trim() || null });
    ElMessage.success("个人资料已保存");
  } catch { ElMessage.error("个人资料保存失败"); }
  finally { saving.value = false; }
}

async function updatePassword() {
  if (!passwords.current || passwords.next.length < 8 || passwords.next !== passwords.repeat) {
    ElMessage.warning("请填写原密码，并确认两次新密码一致且至少 8 个字符。");
    return;
  }
  changing.value = true;
  try {
    await changePassword(passwords.current, passwords.next);
    auth.user = null;
    ElMessage.success("密码已更新，请重新登录");
    await router.replace("/login");
  } catch { ElMessage.error("密码修改失败，请核对原密码及新密码。"); }
  finally { changing.value = false; }
}
</script>

<template>
  <div class="page-heading"><h1>个人中心</h1></div>
  <div class="profile-grid">
    <el-card shadow="never" class="business-card">
      <template #header>我的资料</template>
      <el-descriptions :column="2" border>
        <el-descriptions-item label="用户名">{{ auth.user?.username }}</el-descriptions-item>
        <el-descriptions-item label="姓名">{{ auth.user?.display_name }}</el-descriptions-item>
        <el-descriptions-item label="所属部门">{{ departmentName }}</el-descriptions-item>
        <el-descriptions-item label="职务">{{ auth.user?.job_title || "未填写" }}</el-descriptions-item>
        <el-descriptions-item label="常设职责">{{ duty }}</el-descriptions-item>
      </el-descriptions>
      <el-form label-position="top" class="profile-form" @submit.prevent="save">
        <PersonFields :record="edits" :departments="departments" self />
        <el-button type="primary" native-type="submit" :loading="saving">保存个人资料</el-button>
      </el-form>
    </el-card>
    <el-card shadow="never" class="business-card">
      <template #header>修改密码</template>
      <el-form label-position="top" @submit.prevent="updatePassword">
        <el-form-item label="原密码"><el-input v-model="passwords.current" type="password" autocomplete="current-password" maxlength="128" /></el-form-item>
        <el-form-item label="新密码"><el-input v-model="passwords.next" type="password" autocomplete="new-password" maxlength="128" /></el-form-item>
        <el-form-item label="再输入一次"><el-input v-model="passwords.repeat" type="password" autocomplete="new-password" maxlength="128" /></el-form-item>
        <el-button type="primary" native-type="submit" :loading="changing">修改密码</el-button>
      </el-form>
    </el-card>
  </div>
  <el-card shadow="never" class="business-card profile-form">
    <template #header>参与项目</template>
    <el-table :data="auth.user?.assignments ?? []" empty-text="暂无项目授权">
      <el-table-column prop="project_name" label="调查项目" />
      <el-table-column label="项目角色"><template #default="{ row }">{{ businessRoleLabels[row.role as keyof typeof businessRoleLabels] }}</template></el-table-column>
      <el-table-column label="责任单位"><template #default="{ row }">{{ departments.find(item => item.uid === row.unit_uid)?.name || "—" }}</template></el-table-column>
    </el-table>
  </el-card>
</template>

<style scoped>
.profile-grid { display: grid; grid-template-columns: minmax(0, 1.5fr) minmax(265px, 1fr); gap: 16px; }
.profile-form { margin-top: 16px; }
@media (max-width: 920px) { .profile-grid { grid-template-columns: 1fr; } }
</style>
