<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";

import { listDepartments, type Department } from "../api/auth";
import { batchGrant, businessRoleLabels, copyGrants, findPersonnel, inviteForProject, listGrants, revokeGrant, saveGrant, saveTeam,
  type BusinessRole, type Grant, type GrantReport, type Person } from "../api/business";
import { getMasterDataSnapshot, type MasterDataSnapshot } from "../api/masterData";
import { listProjects, type Project } from "../api/projects";
import { useAuthStore } from "../stores/auth";

const auth = useAuthStore();
const route = useRoute();
const props = defineProps<{ team?: boolean }>();
const projects = ref<Project[]>([]);
const master = ref<MasterDataSnapshot>();
const departments = ref<Department[]>([]);
const projectUid = ref("");
const project = computed(() => projects.value.find((item) => item.project_uid === projectUid.value));
const rows = ref<Grant[]>([]);
const teamName = ref("");
const busy = ref(false);
const createAccount = ref(false);
const form = reactive({ username: "", role: "" as BusinessRole | "", unit_uid: "", display_name: "", password: "", department_uid: "" });
const people = ref<Person[]>([]);
const peopleByUid = reactive(new Map<string, Person>());
const selected = ref<string[]>([]);
const department = ref("");
const loadingPeople = ref(false);
const copyFrom = ref("");
const report = ref<GrantReport[]>([]);
const reviewVisible = ref(false);
const action = ref<(confirm: boolean) => Promise<GrantReport[]>>();
const inviteVisible = ref(false);
const projectInvite = reactive({ label: "", code: "", department_uid: "", max_uses: 20, valid_days: 7 });
let peopleRequest = 0;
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
const departmentNames = computed(() => new Map(departments.value.map(item => [item.uid, item.name])));
const canChooseAffiliation = computed(() => auth.isAdmin || auth.user?.business_roles?.includes("center") ||
  auth.user?.assignments?.some(row => row.project_uid === projectUid.value && row.role === "team_lead"));
const assignableDepartments = computed(() => canChooseAffiliation.value ? departments.value :
  departments.value.filter(item => item.uid === form.unit_uid));
const recommendation = computed(() => {
  const duties = selected.value.map(uid => peopleByUid.get(uid)?.standing_duty);
  if (!duties.length || !duties[0] || !duties.every(duty => duty === duties[0])) return "";
  const role = duties[0] === "staff" ? "surveyor" : duties[0];
  return roleOptions.value.includes(role) ? businessRoleLabels[role] : "";
});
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
watch([projectUid, () => form.role, () => form.unit_uid, department], () => {
  selected.value = [];
  void searchPeople();
});
watch(assignableDepartments, (options) => {
  if (!options.some(item => item.uid === form.department_uid)) form.department_uid = "";
});

async function searchPeople(term = "") {
  const request = ++peopleRequest;
  if (!form.role || (unitOptions.value.length && !form.unit_uid)) { people.value = []; return; }
  loadingPeople.value = true;
  try {
    const result = await findPersonnel({ project_uid: projectUid.value || undefined, role: form.role,
      unit_uid: form.unit_uid || undefined, department_uid: department.value || undefined, search: term });
    if (request === peopleRequest) {
      people.value = result;
      result.forEach(row => peopleByUid.set(row.user_uid, row));
    }
  } catch { if (request === peopleRequest) people.value = []; }
  finally { if (request === peopleRequest) loadingPeople.value = false; }
}

onMounted(async () => {
  try {
    const [data, snapshot, affiliations] = await Promise.all([
      listProjects(),
      auth.hasPermission("master_data.read") ? getMasterDataSnapshot() : Promise.resolve(undefined),
      listDepartments(),
    ]);
    projects.value = data.filter((item) => item.managed);
    master.value = snapshot;
    departments.value = affiliations;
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
  if (!createAccount.value) {
    const payload = { user_uids: [...selected.value], role: form.role, unit_uid: form.unit_uid || null, project_uid: projectUid.value || null };
    await preview(confirm => batchGrant({ ...payload, confirm }));
    return;
  }
  busy.value = true;
  try {
    const { username, role, unit_uid, display_name, password } = form;
    await saveGrant({
      username, role, unit_uid: unit_uid || null, project_uid: projectUid.value || null,
      display_name, password, department_uid: form.department_uid,
    }, createAccount.value);
    Object.assign(form, { username: "", display_name: "", password: "", department_uid: "" });
    await refresh();
    ElMessage.success("业务授权已保存");
  } catch (error) { showError(error); }
  finally { busy.value = false; }
}

async function preview(run: (confirm: boolean) => Promise<GrantReport[]>) {
  busy.value = true;
  try { report.value = await run(false); action.value = run; reviewVisible.value = true; }
  catch (error) { showError(error); }
  finally { busy.value = false; }
}

function previewCopy() {
  const source = copyFrom.value, target = projectUid.value;
  return preview(confirm => copyGrants(source, target, confirm));
}

async function commitGrants() {
  if (!action.value) return;
  busy.value = true;
  try { report.value = await action.value(true); action.value = undefined; await refresh(); }
  catch (error) { showError(error); }
  finally { busy.value = false; }
}

function openProjectInvite() {
  projectInvite.code = "";
  projectInvite.department_uid = form.department_uid;
  inviteVisible.value = true;
}

async function makeProjectInvite() {
  try {
    projectInvite.code = (await inviteForProject({ label: projectInvite.label, role: "participant", standing_duty: "staff",
      department_uid: projectInvite.department_uid, project_uid: projectUid.value, project_role: form.role,
      project_unit_uid: form.unit_uid, max_uses: projectInvite.max_uses, valid_days: projectInvite.valid_days })).code;
  } catch (error) { showError(error); }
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
    <el-form label-position="top" @submit.prevent="submit" class="grant-form">
      <el-radio-group v-model="createAccount"><el-radio-button :value="false">选择已有人员</el-radio-button><el-radio-button :value="true">创建新账号并授权</el-radio-button></el-radio-group>
      <div class="grant-fields">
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
      <template v-if="createAccount">
        <el-form-item label="登录账号"><el-input v-model="form.username" maxlength="80" /></el-form-item>
        <el-form-item label="姓名"><el-input v-model="form.display_name" maxlength="120" /></el-form-item>
        <el-form-item label="初始密码"><el-input v-model="form.password" type="password" show-password autocomplete="new-password" /></el-form-item>
        <el-form-item label="所属部门"><el-select v-model="form.department_uid" filterable placeholder="选择人员的行政部门"><el-option v-for="item in assignableDepartments" :key="item.uid" :label="item.name" :value="item.uid" /></el-select></el-form-item>
      </template>
      <template v-else>
        <el-form-item label="筛选所属部门"><el-select v-model="department" filterable clearable><el-option v-for="item in departments" :key="item.uid" :label="item.name" :value="item.uid" /></el-select></el-form-item>
        <el-form-item label="已有人员"><el-select v-model="selected" multiple filterable remote :remote-method="searchPeople" :loading="loadingPeople" placeholder="按姓名或用户名搜索"><el-option v-for="person in people" :key="person.user_uid" :label="`${person.display_name} · ${person.username} · ${departmentNames.get(person.department_uid || '') || '资料待补全'}`" :value="person.user_uid" /></el-select></el-form-item>
      </template>
      </div>
      <p v-if="recommendation">按常设职责推荐项目角色：{{ recommendation }}</p>
      <el-button type="primary" native-type="submit" :loading="busy" :disabled="!form.role || (unitOptions.length > 0 && !form.unit_uid) || (createAccount ? !form.username || !form.display_name || form.password.length < 8 || !form.department_uid : !selected.length)">{{ createAccount ? "创建并授权" : "预览授权" }}</el-button>
      <el-button v-if="projectUid && form.unit_uid && form.role" @click="openProjectInvite">发放项目注册邀请</el-button>
    </el-form>
  </el-card>
  <el-card v-if="project" shadow="never" class="business-card" style="margin-top:16px">
    <template #header>复制项目人员及责任配置</template>
    <div class="grant-fields"><el-select v-model="copyFrom" filterable placeholder="选择来源项目"><el-option v-for="item in projects.filter(row => row.project_uid !== projectUid)" :key="item.project_uid" :label="item.name" :value="item.project_uid" /></el-select><div><el-button :disabled="!copyFrom" @click="previewCopy">预览复制到当前项目</el-button></div></div>
  </el-card>
  <el-dialog v-model="reviewVisible" title="人员授权范围" width="700px">
    <el-table :data="report" max-height="390" empty-text="没有可处理的授权">
      <el-table-column prop="display_name" label="人员" /><el-table-column label="所属部门"><template #default="{ row }">{{ departmentNames.get(row.department_uid || "") || "—" }}</template></el-table-column><el-table-column label="项目角色"><template #default="{ row }">{{ row.role ? businessRoleLabels[row.role as BusinessRole] : "—" }}</template></el-table-column>
      <el-table-column label="责任单位"><template #default="{ row }">{{ unitNames.get(row.unit_uid) || "—" }}</template></el-table-column>
      <el-table-column label="处理结果"><template #default="{ row }">{{ row.reason || ({ ready: '待确认', duplicate: '已有授权', granted: '已授权' }[row.status as 'ready' | 'duplicate' | 'granted']) }}</template></el-table-column>
    </el-table>
    <template #footer><el-button @click="reviewVisible = false">关闭</el-button><el-button v-if="action" type="primary" :loading="busy" :disabled="!report.some(row => row.status === 'ready')" @click="commitGrants">确认授权</el-button></template>
  </el-dialog>
  <el-dialog v-model="inviteVisible" title="发放项目注册邀请" width="460px" @closed="projectInvite.code = ''">
    <p>{{ project?.name }} · {{ form.role && businessRoleLabels[form.role] }} · {{ unitNames.get(form.unit_uid) }}</p>
    <el-form-item label="所属部门"><el-select v-model="projectInvite.department_uid" filterable placeholder="选择人员的行政部门"><el-option v-for="item in assignableDepartments" :key="item.uid" :label="item.name" :value="item.uid" /></el-select></el-form-item>
    <el-form label-position="top"><el-form-item label="邀请用途"><el-input v-model="projectInvite.label" maxlength="120" /></el-form-item><el-form-item label="人数上限"><el-input-number v-model="projectInvite.max_uses" :min="1" :max="200" /></el-form-item><el-form-item label="有效天数"><el-input-number v-model="projectInvite.valid_days" :min="1" :max="30" /></el-form-item></el-form>
    <el-input v-if="projectInvite.code" :model-value="projectInvite.code" readonly />
    <template #footer><el-button v-if="!projectInvite.code" type="primary" :disabled="!projectInvite.label.trim() || !projectInvite.department_uid" @click="makeProjectInvite">生成口令</el-button></template>
  </el-dialog>
</template>

<style scoped>
.grant-form { max-width: 790px; }
.grant-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(225px, 1fr)); gap: 0 14px; margin-top: 14px; }
.grant-fields :deep(.el-select) { width: 100%; }
</style>
