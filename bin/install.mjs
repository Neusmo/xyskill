#!/usr/bin/env node
import { createHash } from 'node:crypto'
import { cp, lstat, mkdir, mkdtemp, readFile, readdir, rename, rm } from 'node:fs/promises'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const name = 'xys-demand-practice'
const source = fileURLToPath(new URL('../skills/xys-demand-practice/', import.meta.url))
const upgradeVersions = new Map([
  ['f6ce0fa758214e2c83d81713747331484c84f02ca5c6804e74b0dde7a86ff83f', '1.6.1'],
  ['574100e1f35cae2409f47daca99b7072a7c4eba3d5d36cacaefca525b79f761d', '1.6.0'],
  ['517d0d20f324e04a8b8c80058ee9358123afb17497c82a9ace2604cfa4095d9b', '1.5.0'],
  ['7ecb946a3e7041f6a70ab526642c677c882b525e0bd126f900e76e904b29e2de', '1.4.0'],
  ['ff801f67560c3e5388c604dffa9d783f249226c1ff02b71ae4154d3180469987', '1.3.6'],
  ['091f40cc87aa345de14c719ceae18ec438592cc318563cb15880145d04d38f27', '1.3.5'],
  ['310a5d8a5b665c53bd2a70ce1f778ddc474a5908e6bf1d9b093f63482882c1a0', '1.3.4'],
  ['241ba928d554dfadd7c3e3b8dfa286d8843a8652b9213ad7d2018d85d40314c5', '1.3.3'],
  ['6616f1ca4a1dfbb3784c59274e031813fff46d9eddf85b39bb24581d5d0c19e5', '1.3.2'],
  ['bf4f058f9713e6b24d5129485abc937ea8d14f5f9188206af50f9fb4b0d3b469', '1.2.0'],
  ['0175fcbafd659240c7347b97b3d0dfac5c7ad85b04062857f6263b3ae14576c6', '1.3.0'],
  ['7fda471e384b1603ff81968d1358b6faba4bbf7ba36f146aaeead50e4f975f24', '1.3.1'],
  ['f1f81f8606d772ee7c9c3f4e34ea8ced664a6829ff617f773d756563fdd07d9e', '1.3.1'],
])
const upgradePrefix = '.' + name + '-upgrade-'

async function statIfPresent(path) {
  try {
    return await lstat(path)
  } catch (error) {
    if (error.code === 'ENOENT') return undefined
    throw error
  }
}

function sha256(data) {
  return createHash('sha256').update(data).digest('hex')
}

// Include every name and type, including empty directories. Do not follow internal links.
async function fingerprint(root) {
  const entries = []
  async function visit(relative) {
    const directory = join(root, relative)
    for (const item of await readdir(directory, { withFileTypes: true })) {
      const path = relative ? relative + '/' + item.name : item.name
      if (item.isDirectory()) {
        entries.push([path, 'dir'])
        await visit(path)
      } else if (item.isFile()) {
        entries.push([path, sha256(await readFile(join(root, path)))])
      } else {
        entries.push([path, 'other'])
      }
    }
  }
  await visit('')
  entries.sort(([left], [right]) => left < right ? -1 : left > right ? 1 : 0)
  return sha256(JSON.stringify(entries))
}

async function fingerprintAtEntry(target, current) {
  if (!current || (!current.isDirectory() && !current.isSymbolicLink())) return undefined
  try {
    return await fingerprint(target)
  } catch (error) {
    if (error.code === 'ENOENT' || error.code === 'ENOTDIR') return undefined
    throw error
  }
}

function running(pid) {
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    return error.code !== 'ESRCH'
  }
}

// A stopped process may have moved the old directory aside before placing the new one.
async function restoreInterrupted(parent, target) {
  const candidates = []
  for (const item of await readdir(parent, { withFileTypes: true })) {
    if (!item.isDirectory() || !item.name.startsWith(upgradePrefix)) continue
    const pidText = item.name.slice(upgradePrefix.length).split('-')[0]
    if (!/^[1-9][0-9]*$/.test(pidText)) continue
    const previous = join(parent, item.name, 'previous')
    if (!(await statIfPresent(previous))) continue
    if (running(Number(pidText))) throw new Error('升级正在进行，请稍后重试：' + target)
    candidates.push(previous)
  }
  if (candidates.length === 0) return
  if (candidates.length > 1) throw new Error('检测到多份未完成升级的原目录，请先核对：\n' + candidates.join('\n'))
  if (!(await statIfPresent(target))) await rename(candidates[0], target)
}

async function replaceCleanVersion(target, staged, version, installed, oldVersion) {
  const stage = dirname(staged)
  const previous = join(stage, 'previous')
  const backup = join(stage, 'backup-' + oldVersion)
  await rename(target, previous)
  try {
    // Catch edits or replacement by a different directory while the new copy was staged.
    const moved = await lstat(previous)
    if (!moved.isDirectory() || await fingerprint(previous) !== installed) {
      throw new Error('原入口在安装时发生变化。')
    }
    await rename(staged, target)
  } catch (error) {
    if (!(await statIfPresent(target)) && await statIfPresent(previous)) {
      await rename(previous, target)
    }
    if (await statIfPresent(previous)) {
      throw new Error(error.message + '\n原目录保存在：' + previous)
    }
    throw error
  }
  await rename(previous, backup)
  console.log('已从 ' + oldVersion + ' 升级到 ' + version + '：' + target + '\n原版本备份：' + backup)
}

async function install() {
  const args = process.argv.slice(2)
  if (args.length === 1 && ['--help', '-h'].includes(args[0])) {
    console.log(name + ' [--dest <skills 父目录>]\n默认安装到 ~/.agents/skills/' + name + '，可原地升级未修改的公开版本（1.2.0 至 1.5.0）。')
    return
  }
  if (args.length && !(args.length === 2 && args[0] === '--dest' && args[1].trim())) {
    throw new Error('参数格式为 --dest <skills 父目录>，用 --help 查看帮助。')
  }
  const parent = args.length ? resolve(args[1]) : join(homedir(), '.agents', 'skills')
  const target = join(parent, name)
  await mkdir(parent, { recursive: true })
  if (!(await statIfPresent(target))) await restoreInterrupted(parent, target)
  const current = await statIfPresent(target)
  const installed = await fingerprintAtEntry(target, current)
  const desired = await fingerprint(source)
  if (installed === desired) {
    console.log('已安装相同内容：' + target)
    return
  }
  const oldVersion = upgradeVersions.get(installed)
  if (current && (!current.isDirectory() || !oldVersion)) {
    throw new Error('保留了现有同名技能或链接：' + target + '\n请先核对并备份本地内容，或用 --dest 另选目录。')
  }
  const stage = await mkdtemp(join(parent, upgradePrefix + process.pid + '-'))
  const staged = join(stage, 'ready')
  try {
    await cp(source, staged, { recursive: true })
    if (await fingerprint(staged) !== desired) throw new Error('新版文件复制不完整：' + staged)
    if (current) {
      const { version } = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))
      await replaceCleanVersion(target, staged, version, installed, oldVersion)
    } else {
      await rename(staged, target)
      console.log('已安装：' + target)
    }
    console.log('打开 Agent 的新对话，调用 ' + name + '。')
  } finally {
    // The only old copy may still be here after an interruption or rollback failure.
    if (!(await statIfPresent(join(stage, 'previous'))) && !(await statIfPresent(join(stage, 'backup-' + oldVersion)))) {
      await rm(stage, { recursive: true, force: true })
    }
  }
}

install().catch(error => {
  console.error(error.message)
  process.exitCode = 1
})
