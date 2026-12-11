#!/usr/bin/env node
import { cp, lstat, mkdir, mkdtemp, readFile, readdir, rename, rm } from 'node:fs/promises'
import { homedir } from 'node:os'
import { basename, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const name = 'xys-demand-practice'
const source = fileURLToPath(new URL('../skills/xys-demand-practice/', import.meta.url))
const args = process.argv.slice(2)

async function sameContents(original, installed) {
  const expected = await readdir(original, { withFileTypes: true })
  const entries = await readdir(installed, { withFileTypes: true })
  if (expected.length !== entries.length) return false
  const names = new Map(entries.map(item => [item.name, item]))
  for (const item of expected) {
    const found = names.get(item.name)
    if (!found) return false
    const left = join(original, item.name)
    const right = join(installed, item.name)
    if (item.isDirectory() && found.isDirectory()) {
      if (!await sameContents(left, right)) return false
    } else if (item.isFile() && found.isFile()) {
      if (!(await readFile(left)).equals(await readFile(right))) return false
    } else {
      return false
    }
  }
  return true
}

async function existing(path) {
  try {
    return await lstat(path)
  } catch (error) {
    if (error.code === 'ENOENT') return undefined
    throw error
  }
}

async function install() {
  if (args.length === 1 && ['--help', '-h'].includes(args[0])) {
    console.log('xys-demand-practice [--dest <skills 父目录>]\n默认安装到 ~/.agents/skills/xys-demand-practice')
    return
  }
  if (args.length && !(args.length === 2 && args[0] === '--dest' && args[1].trim())) {
    throw new Error('参数格式为 --dest <skills 父目录>，用 --help 查看帮助。')
  }
  const parent = args.length ? resolve(args[1]) : join(homedir(), '.agents', 'skills')
  const target = join(parent, name)
  await mkdir(parent, { recursive: true })
  const current = await existing(target)
  if (current) {
    if ((current.isDirectory() || current.isSymbolicLink()) && await sameContents(source, target)) {
      console.log('已安装相同内容：' + target)
      return
    }
    throw new Error('已存在同名技能或链接：' + target + '\n更换旧版本前，请先移走或备份该目录，再运行安装。')
  }
  const staging = await mkdtemp(join(dirname(target), '.' + basename(target) + '-'))
  try {
    const ready = join(staging, name)
    await cp(source, ready, { recursive: true })
    await rename(ready, target)
  } finally {
    await rm(staging, { recursive: true, force: true })
  }
  console.log('已安装：' + target + '\n打开 Agent 的新对话，调用 xys-demand-practice。')
}

install().catch(error => {
  console.error(error.message)
  process.exitCode = 1
})
