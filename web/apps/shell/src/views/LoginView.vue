<template>
  <div class="login-page">
    <el-card class="login-card" shadow="always">
      <div class="login-brand">
        <el-icon class="login-icon"><Platform /></el-icon>
        <div>
          <div class="login-title">AIOS 智能办公基座</div>
          <div class="login-sub">统一身份登录</div>
        </div>
      </div>

      <el-form ref="formRef" :model="form" :rules="rules" label-position="top" @keyup.enter="onSubmit">
        <!-- 登录表单三个输入框一律不参与浏览器自动填充 / 密码管理器回填：
             用户反馈「打开页面输入框就出现内容」，来源是 autocomplete 提示 + 上次租户名回填。
             这里必须保持空白，由用户逐项显式输入。 -->
        <el-form-item label="租户 / 机构名称" prop="tenantName">
          <el-input v-model="form.tenantName" autocomplete="off" />
        </el-form-item>
        <el-form-item label="用户名" prop="username">
          <el-input v-model="form.username" autocomplete="off" />
        </el-form-item>
        <el-form-item label="密码" prop="password">
          <el-input v-model="form.password" type="password" show-password autocomplete="new-password" />
        </el-form-item>
        <el-button type="primary" class="login-btn" :loading="auth.loading" @click="onSubmit">登 录</el-button>
      </el-form>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const formRef = ref<FormInstance>()
// 不再从 localStorage 回填上次租户名：打开登录页时三个输入框必须全空，
// 避免用户看到「页面一打开就自动出现内容」（浏览器 autofill + 本地回填叠加）。
const form = reactive({
  username: '',
  password: '',
  tenantName: ''
})

const rules: FormRules<typeof form> = {
  tenantName: [
    { required: true, message: '请输入租户名称', trigger: 'blur' },
    {
      // Element Plus 的 required 把「   」当非空，这里补一条纯空白拦截
      validator: (_rule, value: string, callback) => {
        if (typeof value === 'string' && value.trim().length === 0) {
          callback(new Error('租户名称不能只包含空格'))
          return
        }
        callback()
      },
      trigger: 'blur'
    }
  ],
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }]
}

async function onSubmit() {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return
  try {
    const tenantName = form.tenantName.trim()
    await auth.login({ username: form.username, password: form.password, tenantName })
    ElMessage.success(`欢迎回来，${auth.displayName}`)
    // M5：redirect 只接受站内相对路径；//evil.com、http(s):// 外链一律回落 /home
    const raw = typeof route.query.redirect === 'string' ? route.query.redirect : '/home'
    const redirect = (/^\/(?![\/\\])/.test(raw) ? raw : '/home')
    try {
      await router.replace(redirect)
    } catch {
      // 若 Vue Router 导航失败（如 SSR/自动化环境），降级为整页跳转
      window.location.href = redirect
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '登录失败')
  }
}
</script>

<style scoped>
.login-page {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  background: linear-gradient(135deg, #eaf2fe 0%, #f5f7fa 60%, #eef3ff 100%);
}

.login-card {
  width: 380px;
  padding: 8px 8px 4px;
}

.login-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 20px;
}

.login-icon {
  font-size: 32px;
  color: var(--aios-primary);
}

.login-title {
  font-size: 18px;
  font-weight: 600;
}

.login-sub {
  font-size: 12px;
  color: var(--aios-text-sub);
}

.login-btn {
  width: 100%;
}
</style>
