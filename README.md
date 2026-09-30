# FreelanceKit

**FreelanceKit** — учебно-практический Django-проект для фрилансеров, который объединяет работу с клиентами, договорами и счетами в одном интерфейсе.

## Цель проекта

Сделать простой рабочий инструмент, в котором пользователь сможет:

- хранить своих клиентов;
- создавать договоры;
- создавать и отслеживать счета;
- видеть основную информацию на Dashboard.

На первом этапе проект намеренно остаётся небольшим: без лишней архитектуры и дополнительных сервисов.

## MVP

- [x] Авторизация пользователя
- [x] Custom User Model
- [x] Dashboard
- [x] Приложение `client`
- [x] Модель `Client`
- [ ] Список клиентов
- [ ] Создание клиента
- [ ] Редактирование клиента
- [ ] Удаление клиента
- [ ] Contracts
- [ ] Invoices
- [ ] Итоговый Dashboard со статистикой

## Технологии

- Python 3.13
- Django 5.2
- Django ORM
- SQLite — на этапе разработки
- HTML / Django Templates
- Git / GitHub

## Структура проекта

```text
FreelanceKit/
├── accounts/        # Пользователи и авторизация
├── client/          # Работа с клиентами
├── dashboard/       # Главная страница пользователя
├── config/          # Настройки Django-проекта
├── manage.py
└── README.md
```

По мере развития проекта будут добавлены отдельные приложения для договоров и счетов.

## Основные модели

### User

Проект использует собственную модель пользователя через:

```python
AUTH_USER_MODEL = "accounts.User"
```

Это позволяет развивать модель пользователя независимо от стандартной модели Django.

### Client

Каждый клиент принадлежит конкретному пользователю:

```text
User
 │
 │ 1
 │
 │ N
 ▼
Client
```

Основные данные клиента:

```text
Client
├── owner
├── name
├── email
├── phone
├── company
├── notes
├── created_at
└── updated_at
```

Связь `owner` нужна для того, чтобы каждый пользователь видел только своих клиентов.

## Как запустить проект

### 1. Клонировать репозиторий

```bash
git clone https://github.com/akira-ccg/FreelanceKit.git
cd FreelanceKit
```

### 2. Создать виртуальное окружение

Windows:

```powershell
python -m venv .venv
.venv\Scripts\activate
```

Linux / macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Установить Django

```bash
python -m pip install "Django==5.2.17"
```

Позже зависимости проекта стоит вынести в `requirements.txt`.

### 4. Применить миграции

```bash
python manage.py migrate
```

### 5. Проверить проект

```bash
python manage.py check
```

### 6. Создать администратора

```bash
python manage.py createsuperuser
```

### 7. Запустить сервер

```bash
python manage.py runserver
```

После запуска:

```text
http://127.0.0.1:8000/
```

## Как Django обрабатывает запрос

Одна из главных учебных целей проекта — понимать полный путь запроса:

```text
Browser
   ↓
HTTP Request
   ↓
config/urls.py
   ↓
app/urls.py
   ↓
View
   ↓
ORM / Model
   ↓
Database
   ↓
View
   ↓
Template
   ↓
HTTP Response
   ↓
Browser
```

## Работа с моделями

После изменения `models.py`:

```bash
python manage.py makemigrations
python manage.py migrate
```

`makemigrations` создаёт описание изменения схемы базы данных, а `migrate` применяет это изменение к самой базе данных.

## Git workflow

Перед коммитом:

```bash
git status
```

Добавить изменения:

```bash
git add .
```

Создать коммит:

```bash
git commit -m "feat: description"
```

Отправить ветку:

```bash
git push
```

Во время разработки желательно делать отдельные небольшие коммиты для законченных этапов.

## Ближайший этап

Следующая задача проекта — закончить CRUD для клиентов:

```text
Client List
    ↓
Client Detail
    ↓
Client Create
    ↓
Client Update
    ↓
Client Delete
```

При получении клиентов из базы обязательно нужно учитывать владельца:

```python
Client.objects.filter(owner=request.user)
```

Так пользователь не сможет получить клиентов другого аккаунта обычным ORM-запросом приложения.

## Принципы разработки

Проект создаётся одновременно как рабочее приложение и как способ изучения Django.

Основные принципы:

- понимать, кто вызывает код и когда он выполняется;
- понимать путь HTTP-запроса;
- разбираться, какой SQL примерно генерирует ORM;
- не использовать сложную архитектуру без необходимости;
- писать функционал небольшими законченными этапами;
- разбирать ошибки через traceback, а не методом случайных изменений.

## Полезная документация

- [Django 5.2 Documentation](https://docs.djangoproject.com/en/5.2/)
- [Django Models](https://docs.djangoproject.com/en/5.2/topics/db/models/)
- [Django Authentication](https://docs.djangoproject.com/en/5.2/topics/auth/)
- [Django URL Dispatcher](https://docs.djangoproject.com/en/5.2/topics/http/urls/)
- [Django Templates](https://docs.djangoproject.com/en/5.2/topics/templates/)

## Репозиторий

https://github.com/akira-ccg/FreelanceKit

---

Проект находится в активной разработке.
