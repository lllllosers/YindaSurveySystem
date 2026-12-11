<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";

import { businessRoleLabels, listGrants, revokeGrant, saveGrant, saveTeam, type BusinessRole, type Grant } from "../api/business";
import { getMasterDataSnapshot, type MasterDataSnapshot } from "../api/masterData";
import { listProjects, type Project } from "../api/projects";
import { useAuthStore } from "../stores/auth";

const auth = useAuthStore();
const route = useRoute();
const props = defineProps<{ team?: boolean }>();
const projects = ref<Project[]>([]);
const master = ref<MasterDataSnapshot>();
const projectUid = ref("");
const project = computed(() => projects.value.find((item) => item.project_uid === projectUid.value));
const rows = ref<Grant[]>([]);
const teamName = ref("");
const busy = ref(false);
const createAccount = ref(false);
const form = reactive({ username: "", role: "" as BusinessRole | "", unit_uid: "", display_name: "", password: "" });
const officeRoles: BusinessRole[] = ["office_head", "surveyor"];
const departmentRoles: BusinessRole[] = ["team_member", "department_head"];
const roleOptions = computed<BusinessRole[]>(() => {
  if (!projectUid.value) return auth.isAdmin ? ["center"] : [];
  if (auth.isAdmin && !props.team) return ["team_lead", "team_member", "department_head", ...officeRoles, "reader"];
  const roles = auth.user?.business_roles ?? [];
  if (props.team) return roles.includes("center") ? ["team_lead", "team_member"] : ["team_member"];
  if (roles.includes("center") || roles.includes("team_lead")) return ["department_head", ...officeRoles, "reader"];
  return roles.includes("department_head") ? officeRoles : ["surveyor"];
});
const unitOptions = computed(() => {
  if (officeRoles.includes(form.role as BusinessRole)) return master.value?.offices ?? [];
  if (departmentRoles.includes(form.role as BusinessRole)) return master.value?.departments ?? [];
  return [];
});
const unitNames = computed(() => new Map(
  [...(master.value?.departments ?? []), ...(master.value?.offices ?? [])].map((unit) => [unit.stable_uid, unit.name]),
));
const filteredRows = computed(() => rows.value.filter((row) => {
  const teamRole = ["team_lead", "team_member"].includes(row.role);
  return props.team ? teamRole : auth.isAdmin || !teamRole;
}));

function showError(error: unknown) {
  const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail;
  ElMessage.error(typeof detail === "string" ? detail : "操作失败，请核对所选项目和人员授权。");
}

async function refresh() {
  const uid = projectUid.value;
  if (!uid && !auth.isAdmin) return;
  const grants = await listGrants(uid);
  if (uid === projectUid.value) rows.value = grants;
}

watch([projectUid, () => props.team], async () => {
  rows.value = [];
  teamName.value = project.value?.team_name ?? "";
  form.role = roleOptions.value[0] ?? "";
  try { await refresh(); } catch (error) { showError(error); }
});
watch(() => form.role, () => { form.unit_uid = ""; });

onMounted(async () => {
  try {
    const [data, snapshot] = await Promise.all([
      listProjects(),
      auth.hasPermission("master_data.read") ? getMasterDataSnapshot() : Promise.resolve(undefined),
    ]);
    projects.value = data.filter((item) => item.managed);
    master.value = snapshot;
    projectUid.value = projects.value.find((item) => item.project_uid === route.query.project)?.project_uid
      ?? ((!auth.isAdmin || props.team) ? projects.value[0]?.project_uid ?? "" : "");
    form.role = roleOptions.value[0] ?? "";
    if (auth.isAdmin && !projectUid.value) await refresh();
  } catch (error) { showError(error); }
});

async function updateTeam() {
  if (!project.value || !teamName.value.trim()) return;
  try {
    await saveTeam(projectUid.value, teamName.value.trim());
    project.value.team_name = teamName.value.trim();
    ElMessage.success("专班已保存");
  } catch (error) { showError(error); }
}

async function submit() {
  busy.value = true;
  try {
    const { username, role, unit_uid, display_name, password } = form;
    await saveGrant({
      username, role, unit_uid: unit_uid || null, project_uid: projectUid.value || null,
      ...(createAccount.value ? { display_name, password } : {}),
    }, createAccount.value);
    Object.assign(form, { username: "", display_name: "", password: "" });
    await refresh();
    ElMessage.success("业务授权已保存");
  } catch (error) { showError(error); }
  finally { busy.value = false; }
}

async function revoke(row: Grant) {
  const confirmed = await ElMessageBox.confirm(`撤销 ${row.display_name} 的${businessRoleLabels[row.role]}授权？`,
    "撤销授权", { type: "warning" }).then(() => true, () => false);
  if (!confirmed) return;
  try { await revokeGrant(row.id); await refresh(); } catch (error) { showError(error); }
}
</script>

<template>
  <div class="page-heading"><h1>{{ team ? "专班管理" : "项目人员" }}</h1></div>
  <el-card shadow="never" class="business-card">
    <el-form label-position="top">
      <el-form-item label="调查项目">
        <el-select v-model="projectUid" placeholder="选择调查项目" filterable>
          <el-option v-if="auth.isAdmin && !team" label="中心权限" value="" />
          <el-option v-for="item in projects" :key="item.project_uid" :label="item.name" :value="item.project_uid" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="team && project" label="专班名称">
        <el-input v-model="teamName" maxlength="160">
          <template #append><el-button @click="updateTeam">保存专班</el-button></template>
        </el-input>
      </el-form-item>
    </el-form>
    <el-table :data="filteredRows" empty-text="暂无授权记录">
      <el-table-column prop="display_name" label="人员" />
      <el-table-column prop="username" label="登录账号" />
      <el-table-column label="业务角色"><template #default="{ row }">{{ businessRoleLabels[(row as Grant).role] }}</template></el-table-column>
      <el-table-column label="责任单位"><template #default="{ row }">{{ unitNames.get(row.unit_uid) ?? "项目或中心" }}</template></el-table-column>
      <el-table-column label="状态">
        <template #default="{ row }">{{ row.revoked_at ? "已撤销" : "有效" }}</template>
      </el-table-column>
      <el-table-column label="操作" width="110">
        <template #default="{ row }"><el-button v-if="row.can_revoke && !row.revoked_at" link type="danger" @click="revoke(row)">撤销</el-button></template>
      </el-table-column>
    </el-table>
  </el-card>
  <el-card v-if="roleOptions.length" shadow="never" class="business-card" style="margin-top: 16px">
    <template #header>新增业务授权</template>
    <el-form label-position="top" @submit.prevent="submit">
      <el-checkbox v-model="createAccount">同时创建新账号</el-checkbox>
      <el-form-item label="登录账号"><el-input v-model="form.username" maxlength="80" /></el-form-item>
      <template v-if="createAccount">
        <el-form-item label="姓名"><el-input v-model="form.display_name" maxlength="120" /></el-form-item>
        <el-form-item label="初始密码"><el-input v-model="form.password" type="password" show-password autocomplete="new-password" /></el-form-item>
      </template>
      <el-form-item label="业务角色">
        <el-select v-model="form.role">
          <el-option v-for="role in roleOptions" :key="role" :label="businessRoleLabels[role]" :value="role" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="officeRoles.includes(form.role as BusinessRole) || departmentRoles.includes(form.role as BusinessRole)" label="责任单位">
        <el-select v-model="form.unit_uid" filterable>
          <el-option v-for="unit in unitOptions.filter((item) => item.status === 'active')" :key="unit.stable_uid" :label="unit.name" :value="unit.stable_uid" />
        </el-select>
      </el-form-item>
      <el-button type="primary" native-type="submit" :loading="busy" :disabled="!form.username || !form.role">保存授权</el-button>
    </el-form>
  </el-card>
</template>
