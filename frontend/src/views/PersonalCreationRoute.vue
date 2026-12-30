<template>
  <!--
    B2a 正式创作页入口包装：
    - 默认渲染 B1b 合成演示 PersonalCreationView（保留其全部内存模拟与单测）；
    - /personal/creation?mode=real 渲染真实 API 模式 PersonalCreationReal，
      对接隔离后端的快照/写作/版本/导出接口，二者数据与实现严格分离。
  -->
  <PersonalCreationReal v-if="realMode" />
  <PersonalCreationView v-else />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import PersonalCreationView from './PersonalCreationView.vue'
import PersonalCreationReal from '@/components/personal-creation/PersonalCreationReal.vue'

const route = useRoute()
const realMode = computed(() => route.query.mode === 'real')
</script>
