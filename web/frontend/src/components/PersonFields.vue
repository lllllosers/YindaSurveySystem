<script setup lang="ts">
import { standingDutyLabels, type Department, type PersonProfile } from "../api/auth";

defineProps<{ record: PersonProfile; departments: Department[]; self?: boolean; registration?: boolean; manage?: boolean }>();
</script>

<template>
  <div class="person-fields">
    <el-form-item v-if="!self" label="所属部门">
      <el-select v-model="record.department_uid" filterable clearable placeholder="选择中心部门、管理处或水管所" @clear="record.department_uid = null">
        <el-option v-for="item in departments" :key="item.uid" :label="item.name" :value="item.uid" />
      </el-select>
    </el-form-item>
    <el-form-item label="性别">
      <el-select v-model="record.gender" clearable placeholder="选填" @clear="record.gender = null">
        <el-option label="男" value="male" /><el-option label="女" value="female" />
        <el-option label="不填写" value="undisclosed" />
      </el-select>
    </el-form-item>
    <el-form-item v-if="!self" label="职务"><el-input v-model="record.job_title" maxlength="80" placeholder="选填" /></el-form-item>
    <el-form-item label="联系电话"><el-input v-model="record.phone" maxlength="32" type="tel" autocomplete="tel" placeholder="选填" /></el-form-item>
    <el-form-item v-if="registration" label="申请身份">
      <el-select v-model="record.requested_duty" clearable placeholder="由管理员审核" @clear="record.requested_duty = null">
        <el-option v-for="(label, key) in standingDutyLabels" :key="key" :label="label" :value="key" />
      </el-select>
    </el-form-item>
    <el-form-item v-if="manage" label="核定常设职责">
      <el-select v-model="record.standing_duty" clearable @clear="record.standing_duty = null">
        <el-option v-for="(label, key) in standingDutyLabels" :key="key" :label="label" :value="key" />
      </el-select>
    </el-form-item>
  </div>
</template>

<style scoped>
.person-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(155px, 1fr)); column-gap: 14px; }
.person-fields :deep(.el-select) { width: 100%; }
</style>
