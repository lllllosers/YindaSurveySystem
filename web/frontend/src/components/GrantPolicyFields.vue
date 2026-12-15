<script setup lang="ts">
import { computed } from "vue";
import { standingDutyLabels, type Department, type InvitationPolicy } from "../api/auth";
import { businessRoleLabels } from "../api/business";
import type { Project } from "../api/projects";

const props = defineProps<{ policy: InvitationPolicy; departments: Department[]; projects: Project[] }>();
const duties = computed(() => Object.entries(businessRoleLabels).filter(([key]) => key !== "center"));
const units = computed(() => {
  const role = props.policy.project_role;
  if (role === "team_member" || role === "department_head") return props.departments.filter(row => row.kind === "department");
  if (role === "office_head" || role === "surveyor") return props.departments.filter(row => row.kind === "office");
  return [];
});
</script>

<template>
  <div class="policy-grid">
    <el-form-item label="所属部门">
      <el-select v-model="policy.department_uid" clearable filterable placeholder="未指定时保留申请资料" @clear="policy.department_uid = null">
        <el-option v-for="item in departments" :key="item.uid" :label="item.name" :value="item.uid" />
      </el-select>
    </el-form-item>
    <el-form-item label="核定常设职责">
      <el-select v-model="policy.standing_duty" clearable placeholder="可稍后核定" @clear="policy.standing_duty = null">
        <el-option v-for="(label, key) in standingDutyLabels" :key="key" :label="label" :value="key" />
      </el-select>
    </el-form-item>
    <el-form-item label="目标调查项目">
      <el-select v-model="policy.project_uid" clearable filterable placeholder="不预设项目" @clear="policy.project_uid = null" @change="policy.project_role = null; policy.project_unit_uid = null">
        <el-option v-for="item in projects" :key="item.project_uid" :label="item.name" :value="item.project_uid" />
      </el-select>
    </el-form-item>
    <el-form-item v-if="policy.project_uid" label="项目业务角色">
      <el-select v-model="policy.project_role" @change="policy.project_unit_uid = null">
        <el-option v-for="[key, label] in duties" :key="key" :label="label" :value="key" />
      </el-select>
    </el-form-item>
    <el-form-item v-if="policy.project_uid && units.length" label="项目责任单位">
      <el-select v-model="policy.project_unit_uid" filterable>
        <el-option v-for="item in units" :key="item.uid" :label="item.name" :value="item.uid" />
      </el-select>
    </el-form-item>
  </div>
</template>

<style scoped>
.policy-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); column-gap: 14px; }
.policy-grid :deep(.el-select) { width: 100%; }
</style>
